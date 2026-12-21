"""Question CSV validation, the run/resume loop, blind grading, the summary, coverage and drafting."""

from __future__ import annotations

import csv
import json
import random
from pathlib import Path

import pytest

from finmcp_eval import server
from finmcp_eval.backends import ModelTurn, QuotaExhausted
from finmcp_eval.evaluate import RESULT_COLUMNS, ResultsFileError, csv_safe, main, read_results, run_eval
from finmcp_eval.grading import (
    KEY_COLUMNS,
    SHEET_COLUMNS,
    GradingError,
    export_grading,
    mcnemar_exact_p,
    merge_grades,
    summarize,
)
from finmcp_eval.prepare import coverage, draft_questions
from finmcp_eval.questions import TEMPLATE_COLUMNS, QuestionFileError, load_questions

from conftest import TEST_CIK

ROOT = Path(__file__).resolve().parents[1]
HEADER = ",".join(TEMPLATE_COLUMNS)


def write(tmp_path: Path, text: str, name: str = "q.csv") -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def row(qid="q1", question="What was revenue?", answer="USD 5 million", unit="USD millions", ticker="TEST",
        cik="", metric="revenue", fy="2023", doc="10-K", qtype="lookup") -> str:
    return f"{qid},{question},{answer},{unit},{ticker},{cik},{metric},{fy},{doc},{qtype},,,"


# --- Question CSV ----------------------------------------------------------------


def test_template_is_header_only_with_every_column():
    text = (ROOT / "data" / "questions_template.csv").read_text(encoding="utf-8").strip()
    assert text == HEADER
    _, warnings = load_questions(ROOT / "data" / "questions_template.csv")
    assert any("found 0" in w for w in warnings)


def test_committed_question_file_is_valid():
    qs, _ = load_questions(ROOT / "data" / "questions.csv")
    assert all(q.doc_type == "10-K" for q in qs)


def test_loads_valid_rows(tmp_path):
    p = write(tmp_path, HEADER + "\n" + row(ticker="brk.b", metric="revenue;net_income", fy="2022;2023", qtype="calculation") + "\n")
    qs, _ = load_questions(p)
    assert qs[0].ticker == "BRK-B" and qs[0].metrics == ("revenue", "net_income") and qs[0].fiscal_years == (2022, 2023)
    assert qs[0].answer_unit == "USD millions" and qs[0].cik is None


def test_cik_column_allows_a_blank_ticker(tmp_path):
    qs, _ = load_questions(write(tmp_path, HEADER + "\n" + row(ticker="", cik="0000320193") + "\n"))
    assert qs[0].cik == 320193 and qs[0].ticker == ""


def test_reports_all_problems_with_row_numbers(tmp_path):
    p = write(
        tmp_path,
        HEADER
        + "\n"
        + "\n".join(
            [
                row(question=""),
                row(qid="q1", answer=""),
                row(qid="q3", ticker="../x"),
                row(qid="q4", fy="20x3"),
                row(qid="q5", fy="1999"),
                row(qid="q6", qtype="reasoning"),
                row(qid="q7", doc="10-Q"),
                row(qid="q8", ticker="", cik=""),
                row(qid="q9", cik="12ab"),
            ]
        )
        + "\n",
    )
    with pytest.raises(QuestionFileError) as e:
        load_questions(p)
    msg = str(e.value)
    for needle in [
        "row 2 (q1): question text is empty",
        "row 3 (q1): duplicate question_id",
        "row 3 (q1): correct_answer is empty",
        "row 4 (q3): ticker",
        "row 5 (q4): fiscal_year '20x3'",
        "row 6 (q5): fiscal_year '1999' fiscal_year must be between",
        "row 7 (q6): question_type is 'reasoning'",
        "row 8 (q7): doc_type is '10-Q', must be 10-K",
        "row 9 (q8): give a ticker, or a cik",
        "row 10 (q9): cik must be 1-10 digits",
    ]:
        assert needle in msg, needle


def test_missing_columns(tmp_path):
    with pytest.raises(QuestionFileError, match="missing required columns: .*doc_type"):
        load_questions(write(tmp_path, "question_id,question,correct_answer,ticker,metric,fiscal_year,question_type\n"))


def test_validate_command(tmp_path, capsys):
    p = write(tmp_path, HEADER + "\n" + row() + "\n")
    assert main(["validate", "--questions", str(p)]) == 0
    assert "OK  1 question in" in capsys.readouterr().out
    bad = write(tmp_path, HEADER + "\n" + row(doc="8-K") + "\n", "bad.csv")
    assert main(["validate", "--questions", str(bad)]) == 2
    assert "doc_type" in capsys.readouterr().err


# --- Run and resume ----------------------------------------------------------------


class RecordingBackend:
    """Answers every question; records everything the model would have been sent."""

    name, model = "scripted", "scripted-model"

    def __init__(self, fail_on: set[str] | None = None, quota_after: int | None = None) -> None:
        self.sent: list[dict] = []
        self.fail_on = fail_on or set()
        self.quota_after = quota_after

    def start(self, system_instruction, question, tools):
        self.sent.append({"system": system_instruction, "question": question, "tools": tools})
        return question

    async def generate(self, conv):
        from finmcp_eval.backends import BackendError

        if self.quota_after is not None and len(self.sent) > self.quota_after:
            raise QuotaExhausted("Gemini API error 429")
        if any(k in conv for k in self.fail_on):
            raise BackendError("Gemini API error 500")
        if "inject" in conv:
            return ModelTurn('=HYPERLINK("http://x")', [], model_version="v1")
        return ModelTurn("Explained.\nFINAL ANSWER: 5 USD millions", [], model_version="v1")

    def add_tool_results(self, conv, results):  # pragma: no cover
        raise AssertionError


QUESTIONS = "\n".join(
    [
        row("q1", "Plain one?", ticker="AAA", answer="SECRET-GOLD-1", unit="UNIT-ONE"),
        row("q2", "inject?", ticker="BBB", answer="SECRET-GOLD-2", unit="UNIT-TWO"),
        row("q3", "Third one?", ticker="CCC", answer="SECRET-GOLD-3", unit="UNIT-THREE"),
    ]
)


async def test_only_question_text_reaches_the_model(tmp_path):
    qs, _ = load_questions(write(tmp_path, HEADER + "\n" + QUESTIONS + "\n"))
    backend = RecordingBackend()
    await run_eval(qs, ["baseline"], backend, tmp_path / "r.csv")
    from finmcp_eval.agent import SYSTEM_INSTRUCTION

    assert [s["question"] for s in backend.sent] == [q.question for q in qs]
    assert all(s["system"] == SYSTEM_INSTRUCTION for s in backend.sent)  # Fixed text, no metadata added.
    sent = json.dumps([{"q": s["question"], "t": s["tools"]} for s in backend.sent], default=str)
    for q in qs:
        for meta in (q.correct_answer, q.ticker, q.answer_unit, q.question_id, "metric", "fiscal_year"):
            assert meta not in sent, meta
    assert all(s["tools"] is None for s in backend.sent)  # Baseline exposes no tools.


async def test_run_writes_one_row_per_question_and_mode(tmp_path):
    qs, _ = load_questions(write(tmp_path, HEADER + "\n" + QUESTIONS + "\n"))
    out = tmp_path / "r.csv"
    counts = await run_eval(qs, ["baseline"], RecordingBackend(), out)
    rows = read_results(out)
    assert counts == {"done": 0, "ran": 3, "errors": 0, "retried": 0}
    assert [r["mode"] for r in rows] == ["baseline"] * 3
    r = rows[0]
    assert r["final_answer"] == "5 USD millions" and r["answer"].startswith("Explained.")
    assert r["used_tools"] == "false" and r["tool_calls"] == "" and r["model_version"] == "v1"
    assert json.loads(r["settings"])["temperature"] == 0.0
    assert len({x["run_id"] for x in rows}) == 1 and r["run_date"]
    assert rows[1]["answer"].startswith("'=")  # Formula injection neutralized.
    assert all(x["manual_grade"] == "" for x in rows)


async def test_rerun_skips_finished_rows_and_retries_errors(tmp_path):
    qs, _ = load_questions(write(tmp_path, HEADER + "\n" + QUESTIONS + "\n"))
    out = tmp_path / "r.csv"
    await run_eval(qs, ["baseline"], RecordingBackend(fail_on={"Third"}), out)
    first = read_results(out)
    assert [bool(r["error"]) for r in first] == [False, False, True]

    again = RecordingBackend()
    counts = await run_eval(qs, ["baseline"], again, out)
    rows = read_results(out)
    assert counts == {"done": 2, "ran": 1, "errors": 0, "retried": 1}
    assert [s["question"] for s in again.sent] == ["Third one?"]  # Only the failed row ran again.
    assert sorted(r["question_id"] for r in rows) == ["q1", "q2", "q3"]
    assert not any(r["error"] for r in rows)
    assert {r["run_id"] for r in rows} == {first[0]["run_id"]}


async def test_quota_stop_keeps_finished_rows_for_resume(tmp_path):
    qs, _ = load_questions(write(tmp_path, HEADER + "\n" + QUESTIONS + "\n"))
    out = tmp_path / "r.csv"
    with pytest.raises(QuotaExhausted):
        await run_eval(qs, ["baseline"], RecordingBackend(quota_after=2), out)
    assert [r["question_id"] for r in read_results(out)] == ["q1", "q2"]
    counts = await run_eval(qs, ["baseline"], RecordingBackend(), out)
    assert counts["done"] == 2 and counts["ran"] == 1


async def test_resume_refuses_another_model(tmp_path):
    qs, _ = load_questions(write(tmp_path, HEADER + "\n" + QUESTIONS + "\n"))
    out = tmp_path / "r.csv"
    await run_eval(qs, ["baseline"], RecordingBackend(), out)
    other = RecordingBackend()
    other.model = "another-model"
    with pytest.raises(ResultsFileError, match="same model and settings"):
        await run_eval(qs, ["tools"], other, out)


async def test_tools_mode_runs_against_the_real_server(tmp_path, make_sec_client, calendar_doc):
    from finmcp_eval.backends import ToolCall

    class ToolUser(RecordingBackend):
        def start(self, system_instruction, question, tools):
            super().start(system_instruction, question, tools)
            return {"q": question, "step": 0}

        async def generate(self, conv):
            conv["step"] += 1
            if conv["step"] == 1:
                return ModelTurn("", [ToolCall("get_financial_fact", {"ticker": "TEST", "metric": "revenue", "fiscal_year": 2023})])
            return ModelTurn("FINAL ANSWER: 1000 USD", [], model_version="v1")

        def add_tool_results(self, conv, results):
            pass

    qs, _ = load_questions(write(tmp_path, HEADER + "\n" + row() + "\n"))
    sec, _ = make_sec_client(calendar_doc)
    server.set_sec_client(sec)
    try:
        backend = ToolUser()
        await run_eval(qs, ["baseline", "tools"], backend, tmp_path / "r.csv", server_params=server.mcp)
    finally:
        server.set_sec_client(None)
    rows = {r["mode"]: r for r in read_results(tmp_path / "r.csv")}
    assert backend.sent[0]["system"] == backend.sent[1]["system"]  # Same instructions in both modes.
    assert backend.sent[0]["tools"] is None
    assert [t.name for t in backend.sent[1]["tools"]] == ["get_financial_fact", "calculate"]
    assert rows["tools"]["used_tools"] == "true" and rows["tools"]["num_tool_calls"] == "1"
    assert json.loads(rows["tools"]["tool_calls"])[0]["name"] == "get_financial_fact"
    assert json.loads(rows["tools"]["tool_results"])[0]["value"] == 1000


@pytest.mark.parametrize("value,expected", [("-5%", "-5%"), ("-$5", "'-$5"), ("@SUM(A1)", "'@SUM(A1)"), ("ok", "ok"), ("", "")])
def test_csv_safe(value, expected):
    assert csv_safe(value) == expected


# --- Blind grading ----------------------------------------------------------------


def results_file(tmp_path: Path, grades: dict[tuple[str, str], str] | None = None, **extra) -> Path:
    out = tmp_path / "run.csv"
    rows = []
    for qid in ("q1", "q2", "q3", "q4"):
        for mode in ("baseline", "tools"):
            rows.append(
                {
                    "run_id": "R1",
                    "question_id": qid,
                    "question": f"Question {qid}?",
                    "correct_answer": "5",
                    "answer_unit": "USD",
                    "mode": mode,
                    "final_answer": f"{qid} value",
                    "used_tools": "true" if mode == "tools" and qid != "q4" else "false",
                    "num_tool_calls": "2" if mode == "tools" and qid != "q4" else "0",
                    "tool_calls": "[...]" if mode == "tools" else "",
                    "error": extra.get("error", {}).get((qid, mode), ""),
                    "manual_grade": (grades or {}).get((qid, mode), ""),
                }
            )
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=RESULT_COLUMNS)
        w.writeheader()
        w.writerows({c: r.get(c, "") for c in RESULT_COLUMNS} for r in rows)
    return out


def test_blind_export_hides_mode_and_tools(tmp_path):
    out = results_file(tmp_path, error={("q2", "tools"): "tool_round_limit"})
    export_grading(out, rng=random.Random(1))
    with (tmp_path / "run.grading.csv").open(encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        assert tuple(reader.fieldnames) == SHEET_COLUMNS
        sheet = list(reader)
    text = (tmp_path / "run.grading.csv").read_text(encoding="utf-8")
    for leak in ("tools", "baseline", "tool_round_limit", "[...]"):
        assert leak not in text, leak
    assert not any(c in SHEET_COLUMNS for c in ("mode", "tool_calls", "tool_results", "used_tools"))
    assert len(sheet) == 8 and len({s["grading_id"] for s in sheet}) == 8
    assert "run error: no answer" in {s["run_note"] for s in sheet}  # Generic: does not reveal the mode.
    with (tmp_path / "run.grading-key.csv").open(encoding="utf-8") as fh:
        key = list(csv.DictReader(fh))
    assert tuple(key[0]) == KEY_COLUMNS
    # Shuffled: not in results order.
    assert [s["question_id"] for s in sheet] != ["q1", "q1", "q2", "q2", "q3", "q3", "q4", "q4"]


def test_export_refuses_to_overwrite_a_sheet(tmp_path):
    out = results_file(tmp_path)
    export_grading(out)
    with pytest.raises(GradingError, match="already exists"):
        export_grading(out)


def test_merge_puts_grades_back_on_the_right_rows(tmp_path):
    out = results_file(tmp_path)
    export_grading(out, rng=random.Random(3))
    sheet_path = tmp_path / "run.grading.csv"
    with sheet_path.open(encoding="utf-8") as fh:
        sheet = list(csv.DictReader(fh))
    for s in sheet:
        # Grade by the answer text alone, as a blind grader would.
        s["manual_grade"] = "Correct" if s["final_answer"].startswith(("q1", "q3")) else "incorrect"
        s["grader_notes"] = "checked"
    sheet[0]["manual_grade"] = ""  # Left blank on purpose.
    with sheet_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=SHEET_COLUMNS)
        w.writeheader()
        w.writerows(sheet)
    assert merge_grades(out) == 0
    rows = read_results(out)
    graded = [r for r in rows if r["manual_grade"]]
    assert len(graded) == 7
    for r in graded:
        expected = "correct" if r["question_id"] in ("q1", "q3") else "incorrect"
        assert r["manual_grade"] == expected and r["grader_notes"] == "checked"


def test_merge_rejects_unknown_grades_and_changes_nothing(tmp_path):
    out = results_file(tmp_path)
    export_grading(out)
    sheet_path = tmp_path / "run.grading.csv"
    with sheet_path.open(encoding="utf-8") as fh:
        sheet = list(csv.DictReader(fh))
    sheet[0]["manual_grade"] = "mostly right"
    with sheet_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=SHEET_COLUMNS)
        w.writeheader()
        w.writerows(sheet)
    before = out.read_text(encoding="utf-8")
    with pytest.raises(GradingError, match="mostly right"):
        merge_grades(out)
    assert out.read_text(encoding="utf-8") == before


# --- Summary ----------------------------------------------------------------------


def test_summary_counts_and_paired_table(tmp_path, capsys):
    grades = {
        ("q1", "baseline"): "correct", ("q1", "tools"): "correct",
        ("q2", "baseline"): "incorrect", ("q2", "tools"): "correct",
        ("q3", "baseline"): "no_answer", ("q3", "tools"): "correct",
        ("q4", "baseline"): "correct",  # q4 tools is ungraded.
    }
    out = results_file(tmp_path, grades)
    md = tmp_path / "summary.md"
    assert summarize(out, markdown=md) == 0
    text = capsys.readouterr().out
    assert "\x1b[" not in text  # Not a terminal, so no color codes.
    lines = text.splitlines()
    assert lines[0] == "FINMCP EVAL · RUN SUMMARY"
    # Baseline is fully graded, so it shows a score; tools still has one ungraded answer, so it shows a dash.
    assert lines[2].split() == ["Model", "alone", "2", "/", "4"]
    assert lines[3].split()[:6] == ["Model", "with", "MCP", "tools", "—", "/"]
    assert "1 of 4 answers not graded yet" in lines[3]
    assert "Scores are pending until every answer is hand-graded." in text
    assert "PAIRED RESULTS · 3 QUESTIONS GRADED IN BOTH MODES" in text
    assert "Tools fixed 2 and broke 0" in text
    assert "called a tool on 3 of 4 questions (6 calls in all)" in text
    assert any(l.split() == ["q4", "With", "tools", "Complete", "Pending"] for l in lines)

    m = md.read_text(encoding="utf-8")
    assert m.startswith("# FinMCP Eval · Run summary\n")
    assert "| | Model alone | Model with MCP tools |" in m
    assert "| **Score** | **2 / 4** | **— / 4** |" in m
    assert "| Correct | 2 | 3 |" in m
    assert "| Not graded yet | 0 | 1 |" in m
    assert "| Baseline correct | 1 | 0 |" in m
    assert "| Baseline not correct | 2 | 0 |" in m
    assert "| q2 | 5 (USD) | q2 value | Incorrect | q2 value | Correct |" in m
    assert "Grade from the blind sheet" in m


def test_summary_is_pending_before_grading(tmp_path, capsys):
    out = results_file(tmp_path, error={("q2", "tools"): "backend_error"})
    md = tmp_path / "s.md"
    assert summarize(out, markdown=md) == 0
    text = capsys.readouterr().out
    assert "Paired" not in text and "PAIRED" not in text
    assert "1 row; rerun" in text
    m = md.read_text(encoding="utf-8")
    assert "| **Score** | **— / 4** | **— / 4** |" in m
    assert "Error (backend_error)" in m
    assert "Scores are pending" in m
    for digit_score in ("0 / 4", "1 / 4", "2 / 4", "3 / 4", "4 / 4"):
        assert digit_score not in m and digit_score not in text


def test_markdown_cells_escape_model_output(tmp_path):
    from finmcp_eval.grading import build_summary, markdown_summary

    out = results_file(tmp_path)
    rows = read_results(out)
    rows[0]["final_answer"] = "a | b\nnext line"
    m = markdown_summary(build_summary(rows, out))
    assert "a \\| b next line" in m
    assert all(line.count("|") - line.count("\\|") in (0, 3, 4, 7) for line in m.splitlines() if line.startswith("|"))


def test_summary_rejects_unknown_grade(tmp_path):
    out = results_file(tmp_path, {("q1", "baseline"): "half right"})
    with pytest.raises(GradingError):
        summarize(out)


def test_mcnemar():
    assert mcnemar_exact_p(0, 0) == 1.0
    assert mcnemar_exact_p(3, 3) == 1.0
    assert mcnemar_exact_p(0, 6) == pytest.approx(2 / 64)


# --- Coverage and drafting ----------------------------------------------------------


def test_coverage_uses_metadata_and_cik_fallback(tmp_path, make_sec_client, calendar_doc, capsys):
    text = HEADER + "\n" + "\n".join(
        [
            row("q1", metric="revenue", fy="2023;2024", qtype="calculation"),
            row("q2", ticker="GONE", cik=str(TEST_CIK), metric="total_assets", fy="2024"),
            row("q3", ticker="GONE", metric="revenue", fy="2023"),
            row("q4", metric="inventory", fy="2023"),
        ]
    )
    qs, _ = load_questions(write(tmp_path, text + "\n"))
    sec, _ = make_sec_client(calendar_doc)
    out = tmp_path / "coverage.csv"
    assert coverage(qs, out, client=sec) == 0
    printed = capsys.readouterr().out
    assert "every needed figure for 2 of 4 questions" in printed
    assert "1 of 5 lookups failed with an error" in printed
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    status = {(r["question_id"], r["fiscal_year"]): r["status"] for r in rows}
    assert status == {("q1", "2023"): "ok", ("q1", "2024"): "ok", ("q2", "2024"): "ok", ("q3", "2023"): "error", ("q4", "2023"): "not_found"}
    from finmcp_eval.grading import coverage_line

    assert coverage_line(out) == "XBRL coverage: the tool found every needed figure for 2 of 4 questions."


def test_draft_questions_applies_the_rule_in_file_order(tmp_path):
    def jl(path, rows):
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        return path

    docs = jl(
        tmp_path / "docs.jsonl",
        [
            {"doc_name": "A_2019_10K", "doc_type": "10k".upper(), "doc_period": 2019},
            {"doc_name": "B_2022Q2_10Q", "doc_type": "10Q", "doc_period": 2022},
        ],
    )
    qs = jl(
        tmp_path / "q.jsonl",
        [
            {"financebench_id": "fb1", "question": "Q one?", "answer": "$1", "question_type": "metrics-generated",
             "question_reasoning": "Information extraction", "company": "A", "doc_name": "A_2019_10K"},
            {"financebench_id": "fb2", "question": "Q two?", "answer": "$2", "question_type": "domain-relevant",
             "company": "A", "doc_name": "A_2019_10K"},
            {"financebench_id": "fb3", "question": "Q three?", "answer": "$3", "question_type": "metrics-generated",
             "company": "B", "doc_name": "B_2022Q2_10Q"},
            {"financebench_id": "fb4", "question": "Q four?", "answer": "4%", "question_type": "metrics-generated",
             "question_reasoning": "Numerical reasoning", "company": "A", "doc_name": "A_2019_10K"},
        ],
    )
    out = tmp_path / "draft.csv"
    assert draft_questions(qs, docs, out, limit=40) == 0
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    assert [r["financebench_id"] for r in rows] == ["fb1", "fb4"]
    assert rows[0]["doc_type"] == "10-K" and rows[0]["fiscal_year"] == "2019" and rows[0]["ticker"] == ""
    assert "Numerical reasoning" in rows[1]["notes"]
    with pytest.raises(Exception, match="already exists"):
        draft_questions(qs, docs, out)
