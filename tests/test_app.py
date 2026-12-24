"""Basic interaction checks of the Streamlit app with Streamlit's own test runner.

No model or SEC access: runs come from synthetic results files, and the run manager is replaced
where a test needs a run in progress.
"""

from __future__ import annotations

import html
import re
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app_fixtures import questions_csv, result_row, two_question_run, write_results
from finmcp_eval import workbench as wb
from finmcp_eval.evaluate import RESULT_COLUMNS, read_results

APP = str(Path(__file__).resolve().parents[1] / "src" / "finmcp_eval" / "app.py")


@pytest.fixture(autouse=True)
def folders(tmp_path, monkeypatch):
    monkeypatch.setenv("FINMCP_RESULTS_DIR", str(tmp_path / "results"))
    monkeypatch.setenv("FINMCP_DATA_DIR", str(tmp_path / "data"))
    for var in ("GEMINI_API_KEY", "SEC_CONTACT_NAME", "SEC_CONTACT_EMAIL"):
        monkeypatch.delenv(var, raising=False)
    (tmp_path / "data").mkdir()
    wb.set_shared_manager(None)
    yield tmp_path
    wb.set_shared_manager(None)


def start(view: str = "Questions") -> AppTest:
    at = AppTest.from_file(APP, default_timeout=30)
    at.session_state["view"] = view
    at.run()
    assert not at.exception, at.exception
    return at


def texts(at: AppTest) -> str:
    parts = [m.value for m in at.markdown] + [c.value for c in at.caption]
    parts += [str(getattr(m, "value", "")) for m in at.metric] + [str(getattr(m, "label", "")) for m in at.metric]
    return "\n".join(parts).replace("\\", "")  # Drop Markdown escapes to compare plain text.


def button(at: AppTest, label: str):
    return next(b for b in at.button if b.label == label)


def load_from_data_folder(at: AppTest) -> AppTest:
    at.segmented_control(key="q_source").set_value("Data folder").run()
    at.selectbox(key="q_local").set_value("questions.csv").run()
    button(at, "Load this file").click().run()
    assert not at.exception, at.exception
    return at


# --- No data ------------------------------------------------------------------------------


def test_no_data_empty_states():
    at = start("Questions")
    assert "No questions loaded" in texts(at)
    at = start("Runs")
    t = texts(at)
    assert "No validated question set" in t and "No runs yet" in t
    assert button(at, "Run comparison").disabled
    assert len(at.metric) == 0  # No scores at all before there is a run.
    at = start("Evidence")
    assert "No run open" in texts(at)


# --- A valid or invalid CSV -----------------------------------------------------------------


def test_valid_csv_shows_count_and_questions(folders):
    (folders / "data" / "questions.csv").write_text(questions_csv(3))
    at = load_from_data_folder(start("Questions"))
    t = texts(at)
    assert "3 usable questions" in t and "2 lookup · 1 calculation" in t
    assert any("Synthetic test question 1?" in m.value for m in at.markdown)
    assert "TEST-GOLD" in t  # Reference answer, inside its expander, for the reviewer.

    at.text_input(key="q_search").input("question 2").run()
    assert "1 of 3 shown" in texts(at)


def test_invalid_csv_lists_row_problems(folders):
    bad = questions_csv(2).replace("t2,", "t1,")
    (folders / "data" / "questions.csv").write_text(bad)
    at = load_from_data_folder(start("Questions"))
    t = texts(at)
    assert "Needs fixes" in t
    assert "row 3 (t1): duplicate question_id t1" in t
    at = start("Runs")
    at.session_state["qset"] = wb.parse_question_csv(bad.encode())
    at.run()
    assert button(at, "Run comparison").disabled


def test_run_button_needs_settings_then_starts_once(folders, monkeypatch):
    started = []

    class Recorder(wb.RunManager):
        def start(self, questions, out_path, backend):
            started.append((len(questions), out_path.name, backend))
            return True

    wb.set_shared_manager(Recorder())
    at = start("Runs")
    at.session_state["qset"] = wb.parse_question_csv(questions_csv(2).encode())
    at.run()
    assert button(at, "Run comparison").disabled  # Gemini key and SEC contact are missing.
    assert "Missing" in texts(at)

    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("SEC_CONTACT_NAME", "Test User")
    monkeypatch.setenv("SEC_CONTACT_EMAIL", "test@example.com")
    at.run()
    assert "test-key-not-real" not in texts(at)
    assert not button(at, "Run comparison").disabled
    button(at, "Run comparison").click().run()
    assert len(started) == 1 and started[0][0] == 2 and started[0][1].startswith("app-")
    at.run()  # A rerun after a click must not start a second run.
    assert len(started) == 1


# --- Run in progress --------------------------------------------------------------------------


def test_run_in_progress_shows_progress_and_locks_controls(folders, monkeypatch):
    path = two_question_run(folders / "results" / "app-live.csv")

    class Busy(wb.RunManager):
        def status(self):
            return wb.RunStatus(state="running", results_name=path.name, mode="tools", number=8, total=30,
                                question_id="t1")

        def is_writing(self, p):
            return Path(p).resolve() == path.resolve()

    wb.set_shared_manager(Busy())
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setenv("SEC_CONTACT_NAME", "Test User")
    monkeypatch.setenv("SEC_CONTACT_EMAIL", "test@example.com")
    at = AppTest.from_file(APP, default_timeout=30)
    at.session_state["view"] = "Runs"
    at.session_state["qset"] = wb.parse_question_csv(questions_csv(2).encode())
    at.session_state["open_run"] = path.name
    at.run()
    assert not at.exception, at.exception
    t = texts(at)
    assert "With MCP tools" in t
    assert any("Question 8 of 30" in str(p.proto.text) for p in at.get("progress"))
    assert button(at, "Run comparison").disabled
    assert "Grading opens when this run has finished." in t
    grade_buttons = [b for b in at.button if b.key and b.key.startswith("grade-")]
    assert grade_buttons and all(b.disabled for b in grade_buttons)


# --- Completed run and grading ------------------------------------------------------------------


def test_completed_run_shows_not_graded_then_saves_a_grade(folders):
    path = two_question_run(folders / "results" / "run1.csv")
    before = read_results(path)
    at = start("Runs")
    t = texts(at)
    assert [m.value for m in at.metric] == ["— / 2", "— / 2"]
    assert t.count("Not graded") >= 2
    assert "t1-baseline-answer" in "".join(str(h.proto.body) for h in at.get("html"))

    at.button(key="grade-run1.csv-t1-baseline-correct").click().run()
    assert not at.exception, at.exception
    at.text_input(key="notes-run1.csv-t1-baseline").input("Matches the reference").run()
    assert not at.exception, at.exception

    after = read_results(path)
    graded = next(r for r in after if (r["question_id"], r["mode"]) == ("t1", "baseline"))
    assert graded["manual_grade"] == "correct" and graded["grader_notes"] == "Matches the reference"
    for old, new in zip(before, after):
        assert {k: old[k] for k in RESULT_COLUMNS if k not in ("manual_grade", "grader_notes")} == \
               {k: new[k] for k in RESULT_COLUMNS if k not in ("manual_grade", "grader_notes")}
    assert "1 of 2 graded" in texts(at)
    assert [m.value for m in at.metric] == ["— / 2", "— / 2"]  # Still a dash: one answer is ungraded.


def test_blind_grading_hides_the_mode(folders):
    two_question_run(folders / "results" / "run1.csv")
    at = start("Runs")
    at.segmented_control(key="run_view").set_value("Blind grading").run()
    assert not at.exception, at.exception
    blind = [h for h in at.get("html")]
    assert "Answer 1 of 4" in texts(at)
    assert not any("Model alone" in str(h.proto.body) or "With MCP tools" in str(h.proto.body) for h in blind)


def test_evidence_screen_shows_the_sec_source(folders):
    path = two_question_run(folders / "results" / "run1.csv")
    at = AppTest.from_file(APP, default_timeout=30)
    at.session_state["view"] = "Evidence"
    at.session_state["open_run"] = path.name
    at.run()
    assert not at.exception, at.exception
    t = texts(at)
    assert "Selected fact" in t
    assert "PaymentsToAcquirePropertyPlantAndEquipment" in t
    assert "-1,577,000,000" in t
    at.segmented_control(key="ev_mode").set_value("baseline").run()
    assert "No tools in this mode" in texts(at)


def test_open_run_stays_open_when_switching_screens(folders):
    two_question_run(folders / "results" / "run1.csv")
    at = start("Runs")
    at.segmented_control(key="view").set_value("Evidence").run()
    assert not at.exception, at.exception
    t = texts(at)
    assert "No run open" not in t and "Selected fact" in t
    at.segmented_control(key="view").set_value("Runs").run()
    assert [m.value for m in at.metric] == ["— / 2", "— / 2"]


def test_app_refuses_a_public_address(monkeypatch):
    import streamlit as st

    real = st.get_option
    monkeypatch.setattr(st, "get_option", lambda k: "0.0.0.0" if k == "server.address" else real(k))
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    assert "only runs on this computer" in at.error[0].value


# --- Review desk ------------------------------------------------------------------------------


def test_desk_next_to_grade_and_filters(folders):
    from app_fixtures import result_row, write_results

    write_results(folders / "results" / "run1.csv",
                  [result_row("t1", m, manual_grade="correct") for m in ("baseline", "tools")]
                  + [result_row(q, m) for q in ("t2", "t3") for m in ("baseline", "tools")])
    at = start("Runs")
    assert any("Synthetic test question t1?" in m.value.replace("\\", "") for m in at.markdown)
    button(at, "Next to grade").click().run()
    assert not at.exception, at.exception
    assert at.session_state["focus_q"] == "t2"
    assert "2 of 6 answers graded" in str(at.get("progress")[0].proto.text)

    at.segmented_control(key="desk_filter").set_value("to_grade").run()
    assert not at.exception, at.exception
    at.segmented_control(key="desk_filter").set_value("flags").run()
    assert "No answer has an error or an evidence flag." in texts(at)


def test_desk_opens_the_evidence_for_the_open_question(folders):
    two_question_run(folders / "results" / "run1.csv")
    at = start("Runs")
    assert "OK" in texts(at)  # The one-line fact summary under the tools answer.
    button(at, "Open the evidence").click().run()
    assert not at.exception, at.exception
    assert at.session_state["view"] == "Evidence"
    t = texts(at)
    assert "Selected fact" in t and "No run open" not in t


def test_bundled_fonts_exist_and_no_font_service_is_called():
    import tomllib

    root = Path(__file__).resolve().parents[1]
    config = tomllib.loads((root / ".streamlit" / "config.toml").read_text())
    assert config["server"]["enableStaticServing"] is True
    theme = config["theme"]
    assert "http" not in theme["font"] + theme["headingFont"] + theme["codeFont"]
    static = root / "src" / "finmcp_eval" / "static"
    for face in theme["fontFaces"]:
        assert face["url"].startswith("app/static/fonts/")
        assert (static / face["url"].removeprefix("app/static/")).is_file(), face["url"]


# --- One-click grading ----------------------------------------------------------------------


def graded(path, qid, mode):
    return next(r for r in read_results(path) if (r["question_id"], r["mode"]) == (qid, mode))


def test_one_click_grade_clears_on_second_click_and_undo_restores(folders):
    path = two_question_run(folders / "results" / "run1.csv")
    at = start("Runs")
    at.button(key="grade-run1.csv-t1-baseline-incorrect").click().run()
    assert graded(path, "t1", "baseline")["manual_grade"] == "incorrect"
    assert "Saved Incorrect for Model alone on t1." in texts(at)
    button(at, "Undo").click().run()
    assert graded(path, "t1", "baseline")["manual_grade"] == ""
    at.button(key="grade-run1.csv-t1-baseline-correct").click().run()
    at.button(key="grade-run1.csv-t1-baseline-correct").click().run()  # Same grade again clears it.
    assert graded(path, "t1", "baseline")["manual_grade"] == ""
    assert not at.exception, at.exception


def test_grading_both_answers_moves_to_the_next_question(folders):
    two_question_run(folders / "results" / "run1.csv")
    at = start("Runs")
    at.button(key="grade-run1.csv-t1-baseline-correct").click().run()
    assert at.session_state["focus_q"] == "t1"  # One answer left on this question.
    at.button(key="grade-run1.csv-t1-tools-partial").click().run()
    assert at.session_state["focus_q"] == "t2"
    assert "Now on t2." in texts(at)


def test_grade_keys_follow_the_answer_still_to_grade(folders):
    two_question_run(folders / "results" / "run1.csv")
    at = start("Runs")
    keyed = {b.key: b.proto.shortcut for b in at.button if b.key and b.key.startswith("grade-")}
    assert keyed["grade-run1.csv-t1-baseline-correct"] == "1" and not keyed["grade-run1.csv-t1-tools-correct"]
    at.button(key="grade-run1.csv-t1-baseline-correct").click().run()
    at.session_state["focus_q"] = "t1"
    at.run()
    keyed = {b.key: b.proto.shortcut for b in at.button if b.key and b.key.startswith("grade-")}
    assert keyed["grade-run1.csv-t1-tools-correct"] == "1" and not keyed["grade-run1.csv-t1-baseline-correct"]
    assert {b.label: b.proto.shortcut for b in at.button}["Next to grade"].lower() == "n"


def test_quick_notes_are_saved_with_the_typed_note_and_keep_the_grade(folders):
    path = two_question_run(folders / "results" / "run1.csv")
    at = start("Runs")
    at.button(key="grade-run1.csv-t1-baseline-correct").click().run()
    at.session_state["focus_q"] = "t1"
    at.run()
    at.text_input(key="notes-run1.csv-t1-baseline").input("checked twice").run()
    at.button_group(key="tags-run1.csv-t1-baseline").set_value(["Rounding", "Wrong year"]).run()
    assert not at.exception, at.exception
    row = graded(path, "t1", "baseline")
    assert row["manual_grade"] == "correct" and row["grader_notes"] == "Wrong year; Rounding; checked twice"


def test_blind_grading_keys_and_notes_never_name_the_mode(folders):
    path = two_question_run(folders / "results" / "run1.csv")
    at = start("Runs")
    at.segmented_control(key="run_view").set_value("Blind grading").run()
    first = at.session_state["blind-run1.csv"]
    grade_keys = [b.key for b in at.button if b.key and b.key.startswith("grade-")]
    qid, mode = grade_keys[0].split("-")[-3:-1]
    at.button(key=next(k for k in grade_keys if k.endswith("-correct"))).click().run()
    assert graded(path, qid, mode)["manual_grade"] == "correct"
    t = texts(at)
    assert "Saved Correct for answer 1." in t
    # Nothing in blind grading may show which mode an answer came from, not even per-mode counts.
    assert not re.search(r"(Model alone|With MCP tools): ", t)
    assert len(at.metric) == 0
    assert "tool call" not in t and "Source" not in [b.label for b in at.button]
    assert at.session_state["blind-run1.csv"] != first  # Moved on to the next answer to grade.


def test_source_opens_the_full_fact_without_leaving_the_desk(folders):
    two_question_run(folders / "results" / "run1.csv")
    at = start("Runs")
    assert "Selected fact" not in texts(at)
    at.button(key="peek-t1-1").click().run()
    assert not at.exception, at.exception
    t = texts(at)
    assert at.session_state["view"] == "Runs"
    assert "PaymentsToAcquirePropertyPlantAndEquipment" in t and "-1,577,000,000" in t


def test_a_side_by_side_note_never_shows_in_blind_grading(folders):
    two_question_run(folders / "results" / "run1.csv")
    at = start("Runs")
    at.button(key="grade-run1.csv-t1-tools-correct").click().run()
    assert "Saved Correct for With MCP tools on t1." in texts(at)
    at.segmented_control(key="run_view").set_value("Blind grading").run()
    t = texts(at)
    assert "With MCP tools" not in t.split("Answers from both modes")[-1]
    assert "Undo" not in [b.label for b in at.button]


# --- Review desk layout ------------------------------------------------------------------------


def html_text(at: AppTest) -> str:
    return "\n".join(h.proto.body for h in at.get("html"))


def test_question_list_shows_the_full_question_and_opens_it_with_one_click(folders):
    long_q = "What was Synthetic Corp's total revenue in fiscal 2023, as reported in its annual 10-K filing, in USD millions?"
    write_results(folders / "results" / "run1.csv",
                  [result_row(q, m, question=long_q if q == "t2" else f"Short {q}?") for q in ("t1", "t2")
                   for m in ("baseline", "tools")])
    at = start("Runs")
    assert html.escape(long_q) in html_text(at)  # The whole question, not cut off.
    assert not at.dataframe  # No table with a checkbox column for picking a row.
    at.button(key="open-desk-run1_csv-t2").click().run()
    assert not at.exception, at.exception
    assert at.session_state["focus_q"] == "t2"
    assert any(long_q in m.value.replace("\\", "") for m in at.markdown)


def test_list_text_is_escaped_so_it_is_shown_and_never_run(folders):
    write_results(folders / "results" / "run1.csv",
                  [result_row("t1", m, question="<b>bold</b> & <script>x()</script>?") for m in ("baseline", "tools")])
    at = start("Runs")
    body = html_text(at)
    assert "<script>" not in body and "&lt;script&gt;" in body


def test_top_row_keeps_run_details_a_tap_away_and_blind_hides_them(folders):
    two_question_run(folders / "results" / "run1.csv")
    at = start("Runs")
    labels = [p.proto.popover.label for p in at.get("popover")]
    assert labels == ["Run details", "New comparison"]
    assert re.search(r"Model alone: ", texts(at))  # Per-mode counts, inside Run details.
    at.segmented_control(key="run_view").set_value("Blind grading").run()
    assert not re.search(r"(Model alone|With MCP tools): ", texts(at))
    assert at.selectbox(key="run_select")  # The run picker is still there.


def test_answered_badge_only_shows_for_a_problem(folders):
    write_results(folders / "results" / "run1.csv",
                  [result_row("t1", "baseline"),
                   result_row("t1", "tools", error="api_error", error_message="quota", final_answer="", answer="")])
    at = start("Runs")
    badges = [b.proto.body for b in at.get("badge")] if at.get("badge") else []
    shown = " ".join(str(b) for b in badges) + texts(at)
    assert "Answered" not in shown and "Error" in shown


def test_grade_keys_stay_on_model_alone_once_both_answers_are_graded(folders):
    path = two_question_run(folders / "results" / "run1.csv")
    at = start("Runs")
    at.button(key="grade-run1.csv-t1-baseline-correct").click().run()
    at.session_state["focus_q"] = "t1"
    at.run()
    at.button(key="grade-run1.csv-t1-tools-correct").click().run()
    at.session_state["focus_q"] = "t1"
    at.run()
    keyed = {b.key: b.proto.shortcut for b in at.button if b.key and b.key.startswith("grade-")}
    assert keyed["grade-run1.csv-t1-baseline-incorrect"] == "2" and not keyed["grade-run1.csv-t1-tools-incorrect"]
    assert graded(path, "t1", "tools")["manual_grade"] == "correct"
