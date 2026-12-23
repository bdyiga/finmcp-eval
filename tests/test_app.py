"""Basic interaction checks of the Streamlit app with Streamlit's own test runner.

No model or SEC access: runs come from synthetic results files, and the run manager is replaced
where a test needs a run in progress.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app_fixtures import questions_csv, two_question_run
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
    assert all(b.disabled for b in at.get("form_submit_button") if b.label == "Save grade")


# --- Completed run and grading ------------------------------------------------------------------


def test_completed_run_shows_not_graded_then_saves_a_grade(folders):
    path = two_question_run(folders / "results" / "run1.csv")
    before = read_results(path)
    at = start("Runs")
    t = texts(at)
    assert [m.value for m in at.metric] == ["— / 2", "— / 2"]
    assert t.count("Not graded") >= 2
    assert "t1-baseline-answer" in "".join(str(h.proto.body) for h in at.get("html"))

    at.radio(key="grade-run1.csv-t1-baseline").set_value("correct")
    at.text_input(key="notes-run1.csv-t1-baseline").input("Matches the reference")
    next(b for b in at.get("form_submit_button") if b.form_id == "form-run1.csv-t1-baseline").click().run()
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
