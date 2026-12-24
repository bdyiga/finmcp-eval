"""The app's logic without the browser: question upload, runs, evidence, grades and the run manager."""

from __future__ import annotations

import json
import threading

import pytest

from app_fixtures import QUESTION_HEADER, question_line, questions_csv, result_row, two_question_run, write_results
from finmcp_eval import server
from finmcp_eval import workbench as wb
from finmcp_eval.backends import ModelTurn, QuotaExhausted, ToolCall
from finmcp_eval.evaluate import RESULT_COLUMNS, read_results, run_eval
from finmcp_eval.grading import GradingError, save_grade
from finmcp_eval.questions import load_questions


@pytest.fixture(autouse=True)
def folders(tmp_path, monkeypatch):
    monkeypatch.setenv("FINMCP_RESULTS_DIR", str(tmp_path / "results"))
    monkeypatch.setenv("FINMCP_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    return tmp_path


# --- Question upload ----------------------------------------------------------------


def test_valid_upload_is_usable_and_kept_in_memory():
    qset = wb.parse_question_csv(questions_csv(3).encode())
    assert qset.usable and not qset.errors
    assert [q.question_id for q in qset.questions] == ["t1", "t2", "t3"]
    assert any("expected 30 questions" in w for w in qset.warnings)
    assert not list(wb.config.data_dir().iterdir())  # Nothing written to disk.


def test_upload_problems_name_the_row():
    text = "\n".join([
        QUESTION_HEADER,
        question_line("t1", "Fine?"),
        question_line("t1", "Duplicate id?"),
        question_line("t3", ""),
        question_line("t4", "Bad year?", fy="20x3"),
        question_line("t5", "Bad type?", qtype="reasoning"),
    ])
    qset = wb.parse_question_csv(text.encode())
    assert not qset.usable
    joined = "\n".join(qset.errors)
    assert "row 3 (t1): duplicate question_id t1" in joined
    assert "row 4 (t3): question text is empty" in joined
    assert "row 5 (t4): fiscal_year '20x3'" in joined
    assert "row 6 (t5): question_type is 'reasoning'" in joined


@pytest.mark.parametrize(
    "data,message",
    [
        (b"", "empty"),
        (b"\xff\xfe\x00q", "not a text CSV"),
        (b"question_id,question\nq1,caf\xe9?\n", "not UTF-8"),
        (b"question_id,question\nq1,Hi?\n", "missing required columns"),
        (QUESTION_HEADER.encode() + b"\n", "no question rows"),
        (b"x" * (wb.MAX_UPLOAD_BYTES + 1), "larger than"),
    ],
)
def test_bad_files_are_rejected_with_a_message(data, message):
    qset = wb.parse_question_csv(data)
    assert not qset.usable
    assert message in qset.errors[0]


def test_only_listed_data_files_can_be_read(folders):
    (folders / "data" / "mine.csv").write_text(questions_csv(1))
    (folders / "data" / "questions_template.csv").write_text(QUESTION_HEADER + "\n")
    (folders / "secret.csv").write_text(questions_csv(1))
    assert wb.local_question_files() == ["mine.csv"]
    assert wb.read_local_question_file("mine.csv").usable
    for bad in ("../secret.csv", "questions_template.csv", "/etc/passwd"):
        with pytest.raises(FileNotFoundError):
            wb.read_local_question_file(bad)


def test_saving_a_copy_never_overwrites(monkeypatch):
    from datetime import datetime

    class FrozenClock:
        @staticmethod
        def now(tz):
            return datetime(2026, 1, 2, 3, 4, 5, tzinfo=tz)

    monkeypatch.setattr(wb, "datetime", FrozenClock)
    qset = wb.parse_question_csv(questions_csv(1).encode())
    first = wb.save_question_copy(qset)
    assert first == wb.config.data_dir() / "questions-20260102-030405.csv"
    assert first.read_text() == questions_csv(1)
    with pytest.raises(FileExistsError):  # Same name again: refused, never overwritten.
        wb.save_question_copy(qset)
    with pytest.raises(ValueError):
        wb.save_question_copy(wb.parse_question_csv(b""))


def test_search_and_type_filter():
    qset = wb.parse_question_csv(questions_csv(4).encode())
    assert [q.question_id for q in wb.filter_questions(qset.questions, "question 3")] == ["t3"]
    assert [q.question_id for q in wb.filter_questions(qset.questions, "", "calculation")] == ["t2", "t4"]
    assert len(wb.filter_questions(qset.questions, "test corp")) == 4


# --- Runs on disk ----------------------------------------------------------------------


def test_list_runs_skips_other_csvs_and_paths_stay_inside(folders):
    results = folders / "results"
    two_question_run(results / "run1.csv")
    (results / "run1.grading.csv").write_text("grading_id,question\n")
    (folders / "outside.csv").write_text(",".join(RESULT_COLUMNS) + "\n")
    runs = wb.list_runs()
    assert [r.name for r in runs] == ["run1.csv"]
    assert runs[0].questions == 2 and runs[0].rows == 4 and runs[0].graded == 0
    for bad in ("../outside.csv", "run1", "sub/run1.csv", ".hidden.csv"):
        with pytest.raises(FileNotFoundError):
            wb.run_path(bad)


def test_scores_say_not_graded_until_every_answer_is_graded(folders):
    path = two_question_run(folders / "results" / "run.csv")
    rows = read_results(path)
    cards = wb.score_cards(rows, path.name)
    assert [(c["title"], c["score"], c["note"]) for c in cards] == [
        ("Model alone", "— / 2", "Not graded"),
        ("With MCP tools", "— / 2", "Not graded"),
    ]
    save_grade(path, "R-TEST", "t1", "baseline", "correct", "")
    cards = wb.score_cards(read_results(path), path.name)
    assert (cards[0]["score"], cards[0]["note"]) == ("— / 2", "1 of 2 graded")
    save_grade(path, "R-TEST", "t2", "baseline", "partial", "")
    cards = wb.score_cards(read_results(path), path.name)
    assert (cards[0]["score"], cards[0]["note"]) == ("1 / 2", "All 2 graded")  # Partial is not correct.
    assert cards[0]["counts"]["partial"] == 1


def test_overview_and_blind_order(folders):
    rows = read_results(two_question_run(folders / "results" / "run.csv"))
    table = wb.overview_table(wb.pair_rows(rows))
    assert list(table["Question"]) == ["t1", "t2"]
    assert list(table["Model alone grade"]) == ["Not graded", "Not graded"]
    order = wb.blind_order(rows)
    assert order == wb.blind_order(rows)  # Same order every time for this run.
    assert sorted((r["question_id"], r["mode"]) for r in order) == sorted((r["question_id"], r["mode"]) for r in rows)


def test_spreadsheet_quote_is_removed_only_for_display():
    assert wb.display_text("'=1+1") == "=1+1"
    assert wb.display_text("'quoted'") == "'quoted'"


# --- Evidence ---------------------------------------------------------------------------


def _tools_row(calls, results):
    return result_row("t1", "tools", tool_calls=json.dumps(calls), tool_results=json.dumps(results))


def test_evidence_kinds():
    fact = {"name": "get_financial_fact", "args": {}, "ok": True}
    calc = {"name": "calculate", "args": {}, "ok": True}
    row = _tools_row(
        [fact, fact, fact, {**fact, "ok": False}, calc],
        [
            {"status": "ok", "value": 1},
            {"status": "ambiguous", "message": "Several values", "candidates": []},
            {"status": "not_found", "message": "No fact", "available_fiscal_years": [2021]},
            {"error": "SEC request failed"},
            {"operation": "add", "operands": [1, 2], "result": 3, "expression": "1 + 2"},
        ],
    )
    items, problem = wb.evidence_for(row)
    assert problem == ""
    assert [e.kind_label for e in items] == ["Selected fact", "Ambiguous match", "Missing data", "Tool error", "Calculated"]
    assert items[3].message == "SEC request failed"


def test_evidence_for_baseline_and_broken_records():
    assert wb.evidence_for(result_row("t1", "baseline")) == ([], "")
    items, problem = wb.evidence_for(result_row("t1", "tools", tool_calls="[not json"))
    assert items == [] and "could not be read" in problem


def test_fact_fields_keep_sign_unit_and_scale():
    from app_fixtures import SELECTED_FACT

    fields = dict(wb.fact_fields(SELECTED_FACT))
    assert fields["Value"] == "-1,577,000,000"
    assert fields["Unit"] == "USD"
    assert fields["Period"] == "2023-01-01 to 2023-12-31"
    assert fields["XBRL tag"] == "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment"
    assert fields["Filing form"] == "10-K"


def test_source_links_are_sec_only():
    links = wb.source_links({"filing_index_url": "https://www.sec.gov/Archives/edgar/data/1/2/",
                             "source_url": "https://evil.example/x"})
    assert links == [("Filing index on EDGAR", "https://www.sec.gov/Archives/edgar/data/1/2/")]


# --- Grades -----------------------------------------------------------------------------


def test_saving_a_grade_changes_only_grade_and_notes(folders):
    path = two_question_run(folders / "results" / "run.csv")
    before = read_results(path)
    save_grade(path, "R-TEST", "t2", "tools", "Partial", "right value,\nwrong year")
    after = read_results(path)
    for old, new in zip(before, after):
        changed = {k for k in RESULT_COLUMNS if old[k] != new[k]}
        if (new["question_id"], new["mode"]) == ("t2", "tools"):
            assert changed == {"manual_grade", "grader_notes"}
            assert new["manual_grade"] == "partial" and new["grader_notes"] == "right value, wrong year"
        else:
            assert changed == set()
    save_grade(path, "R-TEST", "t2", "tools", "", "")  # Back to not graded.
    assert read_results(path) == before


def test_bad_grades_are_refused(folders):
    path = two_question_run(folders / "results" / "run.csv")
    with pytest.raises(GradingError):
        save_grade(path, "R-TEST", "t1", "tools", "mostly right", "")
    with pytest.raises(GradingError):
        save_grade(path, "R-TEST", "t9", "tools", "correct", "")
    with pytest.raises(GradingError):
        save_grade(path, "R-TEST", "t1", "tools", "correct", "x" * 1001)


def test_notes_cannot_become_spreadsheet_formulas(folders):
    path = two_question_run(folders / "results" / "run.csv")
    save_grade(path, "R-TEST", "t1", "tools", "correct", "=HYPERLINK(1)")
    assert read_results(path)[1]["grader_notes"] == "'=HYPERLINK(1)"


def test_grading_is_refused_while_the_run_is_writing(folders):
    path = two_question_run(folders / "results" / "run.csv")
    mgr = wb.RunManager()
    mgr._writing = path.resolve()
    with pytest.raises(GradingError, match="still in progress"):
        wb.grade_answer(path.name, read_results(path)[0], "correct", "", mgr)


# --- Running ----------------------------------------------------------------------------


class GatedBackend:
    """Answers once `gate` is set, so a test can look at a run in progress."""

    name, model = "scripted", "scripted-model"

    def __init__(self, gate: threading.Event | None = None, quota: bool = False) -> None:
        self.gate, self.quota, self.sent = gate, quota, []

    def start(self, system_instruction, question, tools):
        self.sent.append(tools)
        return {"step": 0}

    async def generate(self, conv):
        if self.gate is not None:
            import asyncio

            while not self.gate.is_set():
                await asyncio.sleep(0.01)
        if self.quota:
            raise QuotaExhausted("429")
        conv["step"] += 1
        if self.sent[-1] and conv["step"] == 1:
            return ModelTurn("", [ToolCall("calculate", {"operation": "add", "operands": [1, 2]})])
        return ModelTurn("FINAL ANSWER: 3 USD", [], model_version="v1")

    def add_tool_results(self, conv, results):
        pass


def _questions(tmp_path, n=2):
    p = tmp_path / "q.csv"
    p.write_text(questions_csv(n))
    return load_questions(p)[0]


async def test_progress_callback_counts_questions_in_each_mode(tmp_path):
    seen = []
    await run_eval(_questions(tmp_path, 2), ["baseline", "tools"], GatedBackend(), tmp_path / "r.csv",
                   server_params=server.mcp, progress=lambda *a: seen.append(a))
    assert seen == [("baseline", 1, 2, "t1"), ("baseline", 2, 2, "t2"), ("tools", 1, 2, "t1"), ("tools", 2, 2, "t2")]


def test_manager_runs_once_and_refuses_a_second_start(tmp_path):
    gate = threading.Event()
    backends = []

    def factory(name):
        backends.append(GatedBackend(gate))
        return backends[-1]

    mgr = wb.RunManager(factory)
    mgr.server_params = server.mcp
    out = tmp_path / "results" / "a.csv"
    qs = _questions(tmp_path, 2)
    assert mgr.start(qs, out, "gemini")
    assert not mgr.start(qs, tmp_path / "results" / "b.csv", "gemini")  # A rerun or second tab cannot start another.
    assert mgr.status().running and mgr.is_writing(out)
    gate.set()
    mgr.wait(30)
    s = mgr.status()
    assert s.state == "finished" and not mgr.is_writing(out)
    rows = read_results(out)
    assert [(r["question_id"], r["mode"]) for r in rows] == [("t1", "baseline"), ("t2", "baseline"),
                                                              ("t1", "tools"), ("t2", "tools")]
    assert len(backends) == 1
    assert backends[0].sent[0] is None  # Baseline got no tool definitions.
    assert not (tmp_path / "results" / "b.csv").exists()


def test_manager_stop_keeps_finished_answers(tmp_path):
    gate = threading.Event()
    mgr = wb.RunManager(lambda name: GatedBackend(gate))
    out = tmp_path / "results" / "a.csv"
    assert mgr.start(_questions(tmp_path, 3), out, "gemini")
    for _ in range(3000):  # Wait until the first question has started.
        if mgr.status().number == 1:
            break
        threading.Event().wait(0.01)
    mgr.request_stop()
    gate.set()
    mgr.wait(30)
    s = mgr.status()
    assert s.state == "stopped" and "saved" in s.message
    assert len(read_results(out)) == 1  # The question already started finished; nothing after it ran.


def test_manager_reports_quota_without_losing_rows(tmp_path):
    mgr = wb.RunManager(lambda name: GatedBackend(quota=True))
    out = tmp_path / "results" / "a.csv"
    assert mgr.start(_questions(tmp_path, 1), out, "gemini")
    mgr.wait(30)
    assert mgr.status().state == "stopped" and "quota" in mgr.status().message
    assert out.exists()


def test_manager_reports_config_errors(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    mgr = wb.RunManager()
    assert mgr.start(_questions(tmp_path, 1), tmp_path / "results" / "a.csv", "gemini")
    mgr.wait(30)
    assert mgr.status().state == "failed" and "GEMINI_API_KEY" in mgr.status().message


def test_preflight_shows_only_whether_secrets_are_set(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "sk-very-secret-value")
    monkeypatch.delenv("SEC_CONTACT_NAME", raising=False)
    checks = {name: (ok, detail) for name, ok, detail in wb.preflight("gemini")}
    assert checks["Gemini API key"] == (True, "Set")
    assert checks["SEC contact"][0] is False
    assert "sk-very-secret-value" not in repr(checks)


def test_same_questions_requires_identical_text(tmp_path):
    rows = [result_row("t1", "baseline", question="Synthetic test question 1?")]
    qs = tuple(_questions(tmp_path, 2))
    assert wb.same_questions(rows, qs)
    assert not wb.same_questions([result_row("t1", "baseline", question="Changed?")], qs)
    write_results(tmp_path / "x.csv", rows)


# --- Review desk ------------------------------------------------------------------------


def desk_pairs():
    ambiguous = {"status": "ambiguous", "metric": "revenue", "message": "Two values match.", "candidates": []}
    rows = [
        result_row("t1", "baseline", manual_grade="correct"),
        result_row("t1", "tools", manual_grade="correct"),
        result_row("t2", "baseline"),
        result_row("t2", "tools", tool_results=json.dumps([ambiguous])),
        result_row("t3", "baseline", manual_grade="incorrect"),
        result_row("t3", "tools", error="quota", error_message="Quota reached"),
    ]
    return wb.pair_rows(rows)


def test_desk_rows_show_grades_and_the_worst_fact_marker():
    rows = {r["ID"]: r for r in wb.desk_rows(desk_pairs())}
    assert rows["t1"]["Model alone"] == "Correct" and rows["t1"]["Facts"] == "1 OK"
    assert rows["t2"]["With tools"] == "—" and rows["t2"]["Facts"] == "AMBIGUOUS"
    assert rows["t3"]["Model alone"] == "Incorrect" and rows["t3"]["Facts"] == "Run error"


def test_desk_filters_and_next_to_grade():
    pairs = desk_pairs()
    assert [p.question_id for p in wb.filter_pairs(pairs, "to_grade")] == ["t2", "t3"]
    assert [p.question_id for p in wb.filter_pairs(pairs, "flags")] == ["t2", "t3"]
    assert [p.question_id for p in wb.filter_pairs(pairs, "all")] == ["t1", "t2", "t3"]
    assert wb.next_to_grade(pairs, "t1") == "t2"
    assert wb.next_to_grade(pairs, "t3") == "t2"  # Wraps round.
    graded = wb.pair_rows([result_row("t1", m, manual_grade="correct") for m in ("baseline", "tools")])
    assert wb.next_to_grade(graded, "t1") is None


def test_evidence_rows_one_line_per_call():
    row = result_row(
        "t1", "tools",
        tool_calls=json.dumps([{"name": "get_financial_fact", "args": {"metric": "revenue"}, "ok": True},
                               {"name": "calculate", "args": {}, "ok": True},
                               {"name": "get_financial_fact", "args": {"metric": "net_income"}, "ok": True}]),
        tool_results=json.dumps([{"status": "ok", "metric": "revenue", "value": 1200, "form": "10-K",
                                  "filed": "2024-02-15", "taxonomy": "us-gaap", "tag": "Revenues"},
                                 {"expression": "1200 / 1000 - 1", "result": 0.2},
                                 {"status": "not_found", "message": "No fact."}]),
    )
    items, problem = wb.evidence_for(row)
    lines = wb.evidence_rows(items)
    assert not problem and [x["Status"] for x in lines] == ["OK", "OK", "MISSING"]
    assert lines[0]["Value"] == "1,200" and lines[0]["Tag or expression"] == "us-gaap:Revenues"
    assert lines[1]["Tag or expression"] == "1200 / 1000 - 1"
    assert lines[2]["Metric"] == "net_income"  # Taken from the request when the result has none.
    assert wb.fact_status(row) == "MISSING"


# --- Gap to the reference and quick notes ------------------------------------------------------


@pytest.mark.parametrize(("answer", "ref", "unit", "hint"), [
    ("1500 USD millions", "1577", "USD millions", "4.9% below the reference"),
    ("1,577 USD millions", "1577", "USD millions", "Matches the reference"),
    ("18.5 percent", "20.0", "percent", "1.5 points below the reference"),
    ("20.0%", "20", "percent", "Matches the reference"),
    ("5.4 USD billions", "5600", "USD millions", "3.6% below the reference"),
    ("310 USD millions", "305", "USD millions", "1.6% above the reference"),
])
def test_reference_gap_compares_when_units_are_clear(answer, ref, unit, hint):
    assert wb.reference_gap(answer, ref, unit) == hint


@pytest.mark.parametrize(("answer", "ref", "unit"), [
    ("UNKNOWN", "5.6", "USD billions"),                      # No number.
    ("1577", "1577", "USD millions"),                         # Answer gives no scale.
    ("1577 EUR millions", "1577", "USD millions"),            # Different currency.
    ("-1577 USD millions", "1577", "USD millions"),           # Different sign.
    ("Revenue was 1200 in fiscal 2023", "1200", "USD millions"),  # Two numbers.
    ("0.42", "42", "percent"),                                # A ratio against a percent.
    ("1.2 million or 1.2 billion", "1.2", "USD billions"),    # Two scales.
])
def test_reference_gap_says_nothing_when_units_are_unclear(answer, ref, unit):
    assert wb.reference_gap(answer, ref, unit) == ""


def test_quick_notes_round_trip():
    tags, free = wb.split_notes("Rounding; checked twice; Wrong year")
    assert tags == ["Rounding", "Wrong year"] and free == "checked twice"
    assert wb.join_notes(tags, free) == "Wrong year; Rounding; checked twice"
    assert wb.join_notes([], "") == ""


def test_active_mode_is_the_first_answer_still_to_grade():
    pair = wb.pair_rows([result_row("t1", "baseline", manual_grade="correct"), result_row("t1", "tools")])[0]
    assert wb.active_mode(pair) == "tools"
    done = wb.pair_rows([result_row("t1", m, manual_grade="correct") for m in ("baseline", "tools")])[0]
    assert wb.active_mode(done) is None
