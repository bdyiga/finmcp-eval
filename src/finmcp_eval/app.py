"""FinMCP Eval: the local research workbench.

Start it from the project folder with

    uv run --env-file .env finmcp-app

It serves on http://127.0.0.1:8501 only. Three screens: Questions (load and check the question
CSV), Runs (run the comparison, reopen a run, grade by hand) and Evidence (the tool calls and SEC
sources behind each answer). Nothing here invents questions, answers or scores: empty states say
"Not graded" or "— / N".
"""

from __future__ import annotations

import html
import re
import sys
from pathlib import Path
from typing import Any

import streamlit as st

from finmcp_eval import workbench as wb
from finmcp_eval.evaluate import MODES, answer_status
from finmcp_eval.grading import GradingError

INK = "#17232D"
IVORY = "#F5F1E8"
BRASS = "#B18A50"
LOCAL_ADDRESSES = {"127.0.0.1", "localhost", "::1"}
VIEWS = ("Questions", "Runs", "Evidence")
STATUS_BADGE = {"Complete": ("Answered", "blue"), "No final answer": ("No final answer", "orange"),
                "Error": ("Error", "red")}
EVIDENCE_COLOR = {"selected": "blue", "ambiguous": "orange", "missing": "gray", "error": "red",
                  "calculated": "green"}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def md(text: Any) -> str:
    """Escape untrusted text (CSV cells, model output) so Markdown shows it literally."""
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|<>~$:])", r"\\\1", str(text))


def manager() -> wb.RunManager:
    """One run manager for the whole app process, shared by every browser tab and rerun."""
    return wb.shared_manager()


def answer_panel(label: str, text: str, *, large: bool = True) -> None:
    """The dark answer panel. Text is HTML-escaped; it is shown, never interpreted."""
    size = "1.4rem" if large else "1rem"
    st.html(
        f'<div style="background:{INK};color:{IVORY};border-radius:10px;padding:18px 22px;">'
        f'<div style="color:{BRASS};font-size:0.72rem;letter-spacing:0.1em;text-transform:uppercase;">'
        f"{html.escape(label)}</div>"
        f'<div style="font-size:{size};line-height:1.4;margin-top:6px;white-space:pre-wrap;'
        f'overflow-wrap:anywhere;">{html.escape(text)}</div></div>'
    )


def label_value(label: str, value: str, *, code: bool = False) -> None:
    st.caption(label)
    st.markdown(f"`{value}`" if code and "`" not in value else md(value) if value else "—")


def empty_state(title: str, body: str) -> None:
    with st.container(border=True):
        st.markdown(f"**{title}**")
        st.caption(body)


def open_rows() -> list[dict[str, str]] | None:
    name = st.session_state.get("open_run", "")
    if not name:
        return None
    try:
        return wb.load_run(name)
    except (FileNotFoundError, wb.ResultsFileError):
        st.session_state["open_run"] = ""
        return None


def focus(ids: list[str]) -> str | None:
    """The open question, shared by every screen. Falls back to the first one listed."""
    if not ids:
        return None
    current = st.session_state.get("focus_q")
    if current not in ids:
        current = st.session_state["focus_q"] = ids[0]
    return current


def set_focus(qid: str | None) -> None:
    if qid:
        st.session_state["focus_q"] = qid
        # A new table key drops a row selection that no longer matches the open question.
        st.session_state["pick_nonce"] = st.session_state.get("pick_nonce", 0) + 1


def pick_table(rows: list[dict[str, str]], ids: list[str], key: str, *, height: int = 560) -> None:
    """The question list. Click a row to open that question; the open one is marked with ▸."""
    current = st.session_state.get("focus_q")
    table_key = f"{key}-{st.session_state.get('pick_nonce', 0)}"

    def chosen() -> None:
        picked = st.session_state[table_key]["selection"]["rows"]
        if picked:
            st.session_state["focus_q"] = ids[picked[0]]

    st.dataframe(
        [{"": "▸" if qid == current else "", **row} for qid, row in zip(ids, rows)],
        key=table_key, on_select=chosen, selection_mode="single-row", hide_index=True, width="stretch",
        height=min(38 + 35 * len(rows), height),
        column_config={"": st.column_config.TextColumn("", width=24), "ID": st.column_config.TextColumn(width=56),
                       "Question": st.column_config.TextColumn(width="large")},
    )


def step_buttons(ids: list[str], key: str, *, extra: tuple[str, str | None] | None = None) -> None:
    """Previous and Next through `ids`, plus an optional (label, target) button such as Next to grade."""
    current = focus(ids)

    def step(delta: int) -> None:
        i = ids.index(current) if current in ids else 0
        set_focus(ids[(i + delta) % len(ids)])

    cols = st.columns(3 if extra else 2)
    cols[0].button("Previous", key=f"{key}-prev", on_click=step, args=(-1,), width="stretch")
    if extra:
        label, target = extra
        cols[1].button("Next", key=f"{key}-next", on_click=step, args=(1,), width="stretch")
        cols[2].button(label, key=f"{key}-extra", on_click=set_focus, args=(target,), type="primary",
                       disabled=target is None, width="stretch")
    else:
        cols[1].button("Next", key=f"{key}-next", on_click=step, args=(1,), width="stretch")


# ---------------------------------------------------------------------------
# Page frame
# ---------------------------------------------------------------------------


def render() -> None:
    st.set_page_config(page_title="FinMCP Eval", layout="wide", initial_sidebar_state="collapsed")
    address = st.get_option("server.address")
    if address not in LOCAL_ADDRESSES:
        st.error("FinMCP Eval only runs on this computer. Start it with `uv run --env-file .env finmcp-app`, "
                 "which serves on 127.0.0.1.")
        st.stop()

    st.session_state.setdefault("view", "Questions")
    st.session_state.setdefault("open_run", "")

    name_col, nav_col, info_col = st.columns([2, 4, 3], vertical_alignment="center")
    name_col.markdown("#### FinMCP Eval")
    with nav_col:
        st.segmented_control("Screen", VIEWS, key="view", required=True, label_visibility="collapsed")
    info_col.caption("Local only · 127.0.0.1 · one model, alone and with two MCP tools, graded by hand",
                     help="Compare one model on FinanceBench lookup and calculation questions, alone and "
                          "with an SEC XBRL facts lookup and a calculator. Check each figure, trace its "
                          "source, and grade by hand.")
    st.divider()

    view = st.session_state["view"]
    if view == "Questions":
        questions_view()
    elif view == "Runs":
        runs_view()
    else:
        evidence_view()


# ---------------------------------------------------------------------------
# Questions
# ---------------------------------------------------------------------------


def questions_view() -> None:
    list_col, detail_col = st.columns([2, 3], gap="large")
    with list_col:
        st.subheader("Question set")
        source = st.segmented_control("Source", ("Upload a CSV", "Data folder"), key="q_source",
                                      default="Upload a CSV", required=True)
        if source == "Upload a CSV":
            upload = st.file_uploader(
                "Question CSV", type=["csv"], key="q_upload",
                help="Use the columns in data/questions_template.csv. The file stays in memory unless you save a copy.",
            )
            if upload is not None:
                if st.session_state.get("q_upload_id") != upload.file_id:  # Parse each upload once.
                    st.session_state["qset"] = wb.parse_question_csv(upload.getvalue(), source="uploaded file")
                    st.session_state["q_upload_id"] = upload.file_id
        else:
            names = wb.local_question_files()
            if not names:
                st.caption("No question CSVs in the data folder yet.")
            else:
                pick, load = st.columns([3, 1], vertical_alignment="bottom")
                name = pick.selectbox("File in the data folder", names, key="q_local")
                if load.button("Load this file", key="q_local_load", width="stretch"):
                    st.session_state["qset"] = wb.read_local_question_file(name)
        qset = st.session_state.get("qset")
        validation_panel(qset)
        shown = question_list(qset) if qset is not None and qset.usable else None

    with detail_col:
        if shown is None:
            empty_state("Nothing to show yet", "The question you pick on the left opens here, with its "
                                               "reference answer and any answers from the open run.")
        elif not shown:
            empty_state("No matches", "Try other words or another type.")
        else:
            ids = [q.question_id for q in shown]
            step_buttons(ids, "q_step")
            qid = focus(ids)
            question_panel(next(q for q in shown if q.question_id == qid))


def validation_panel(qset: wb.QuestionSet | None) -> None:
    if qset is None:
        empty_state(
            "No questions loaded",
            "Upload the CSV with your 30 FinanceBench questions. Only the question text is ever sent "
            "to the model; correct answers and metadata stay on this computer.",
        )
        return
    with st.container(border=True):
        if qset.errors:
            st.badge("Needs fixes", color="red")
            n = len(qset.errors)
            st.markdown(f"**{n} {'issue' if n == 1 else 'issues'} in {md(qset.source)}.** "
                        "Fix the CSV and load it again. Nothing from this file will be run.")
            st.markdown("\n".join(f"- {md(e)}" for e in qset.errors[:50]))
            if n > 50:
                st.caption(f"…and {n - 50} more.")
            return
        st.badge("Valid", color="blue")
        n = len(qset.questions)
        lookups = sum(q.question_type == "lookup" for q in qset.questions)
        st.markdown(f"**{n} usable {'question' if n == 1 else 'questions'}** from {md(qset.source)}")
        st.caption(f"{lookups} lookup · {n - lookups} calculation")
        for w in qset.warnings:
            st.markdown(f":orange-badge[Note] {md(w)}")
        if qset.raw:
            if st.button("Save a copy to the data folder", key="q_save"):
                path = wb.save_question_copy(qset)
                st.toast(f"Saved as data/{path.name}")


def question_list(qset: wb.QuestionSet) -> list[Any]:
    search = st.text_input("Search", key="q_search", placeholder="ID, company, ticker, metric or words")
    qtype = st.segmented_control("Type", ("All", "Lookup", "Calculation"), key="q_type",
                                 default="All", required=True)
    shown = wb.filter_questions(qset.questions, search, "" if qtype == "All" else qtype.lower())
    st.caption(f"{len(shown)} of {len(qset.questions)} shown")
    if shown:
        focus([q.question_id for q in shown])
        pick_table(
            [{"ID": q.question_id, "Type": q.question_type.title(), "Company": q.company_name or q.ticker,
              "Year": ", ".join(map(str, q.fiscal_years)), "Question": " ".join(q.question.split())[:70]}
             for q in shown],
            [q.question_id for q in shown], "q_table", height=460,
        )
    return shown


def question_panel(q: Any) -> None:
    with st.container(border=True):
        st.caption(f"{q.question_id} · {q.question_type.title()} · {q.doc_type}")
        st.markdown(f"### {md(q.question)}")
        cols = st.columns(3)
        with cols[0]:
            label_value("Company", " · ".join(x for x in (q.company_name, q.ticker) if x)
                        or (f"CIK {q.cik}" if q.cik else ""))
        with cols[1]:
            label_value("Metric", ", ".join(q.metrics))
        with cols[2]:
            label_value("Fiscal year", ", ".join(map(str, q.fiscal_years)))
        with st.expander("Reference answer (for the reviewer)"):
            st.markdown(md(q.correct_answer) + (f" · {md(q.answer_unit)}" if q.answer_unit else ""))
            st.caption("Never sent to the model.")

        rows = open_rows()
        mine = {r["mode"]: r for r in (rows or []) if r["question_id"] == q.question_id}
        st.write("")
        if not mine:
            st.caption("Answers appear here once a run that includes this question is open on the Runs screen.")
            return
        mode = st.segmented_control("Answer", MODES, key="q_answer_mode", default="tools", required=True,
                                    format_func=wb.MODE_NAMES.get)
        row = mine.get(mode)
        if row is None:
            st.caption("This mode has not answered this question yet.")
            return
        answer_block(row)
        if mode == "tools":
            with st.expander("View SEC source"):
                evidence_list(row, compact=True)


# ---------------------------------------------------------------------------
# Answers, evidence and grades (shared by Runs and Evidence)
# ---------------------------------------------------------------------------


def answer_block(row: dict[str, str], *, label: str = "Final answer") -> None:
    status = answer_status(row)
    text, color = STATUS_BADGE[status]
    st.badge(text, color=color)
    if status == "Error":
        answer_panel(label, "No answer")
        st.caption(f"Run error ({md(row['error'])}): {md(wb.display_text(row['error_message'])[:400])}")
    else:
        answer_panel(label, wb.display_text(row["final_answer"]) or "No FINAL ANSWER line")
    with st.expander("Full answer"):
        st.text(wb.display_text(row["answer"]) or "(empty)")


def tool_use_caption(row: dict[str, str]) -> None:
    if row["mode"] != "tools" or row["error"]:
        return
    n = int(row["num_tool_calls"] or 0)
    st.caption("No tool calls" if n == 0 else f"{n} tool {'call' if n == 1 else 'calls'}")


def evidence_list(row: dict[str, str], *, compact: bool = False) -> None:
    items, problem = wb.evidence_for(row)
    if problem:
        st.markdown(f":red-badge[Unreadable] {md(problem)}")
        return
    if not items:
        st.caption("The model answered without calling a tool, so there is no source to check.")
        return
    for ev in items:
        evidence_card(ev, compact=compact)


def evidence_card(ev: wb.Evidence, *, compact: bool = False) -> None:
    with st.container(border=True):
        head, badge = st.columns([4, 2], vertical_alignment="center")
        head.markdown(f"**{ev.number} · `{ev.tool or 'unknown tool'}`**")
        with badge:
            st.badge(ev.kind_label, color=EVIDENCE_COLOR[ev.kind])
        r = ev.result
        if ev.kind == "selected":
            fields = wb.fact_fields(r)
            per_row = 2 if compact else 3
            for i in range(0, len(fields), per_row):
                cols = st.columns(per_row)
                for col, (label, value) in zip(cols, fields[i:i + per_row]):
                    with col:
                        label_value(label, value, code=label in ("XBRL tag", "Accession number"))
            selection = r.get("selection") or {}
            if selection.get("explanation"):
                st.caption(f"Why this fact: {md(selection['explanation'])}")
            if selection.get("confidence"):
                st.caption(f"Match confidence: {md(selection['confidence'])}")
            if r.get("restatement_note"):
                st.markdown(f":orange-badge[Possible restatement] {md(r['restatement_note'])}")
            for alt in r.get("alternatives") or []:
                st.caption(f"Other tag {md(alt.get('tag', ''))} reports {md(alt.get('values', ''))}")
            links = wb.source_links(r)
            if links:
                st.markdown(" · ".join(f"[{label}]({url})" for label, url in links))
        elif ev.kind == "ambiguous":
            st.markdown(md(ev.message or "Several values match; none was chosen."))
            cands = [c for c in r.get("candidates") or [] if isinstance(c, dict)]
            if cands:
                st.dataframe(
                    [{"Value": wb.format_value(c.get("value")), "Start": c.get("period_start") or "",
                      "End": c.get("period_end") or "", "Form": c.get("form") or "", "Filed": c.get("filed") or "",
                      "Accession": c.get("accession_number") or ""} for c in cands],
                    hide_index=True, width="stretch",
                )
            if r.get("tag"):
                st.caption(f"XBRL tag `{md(r['tag'])}`")
        elif ev.kind == "missing":
            st.markdown(md(ev.message or "No matching fact."))
            years = r.get("available_fiscal_years") or []
            if years:
                st.caption("Years with data: " + ", ".join(md(y) for y in years[-12:]))
        elif ev.kind == "calculated":
            expression = str(r.get("expression", ""))
            shown = f"`{expression}`" if "`" not in expression else md(expression)  # Code spans show text as is.
            st.markdown(f"{shown} = **{md(wb.format_value(r.get('result')))}**")
            if "rounded_to" in r:
                st.caption(f"Rounded to {md(r['rounded_to'])} decimal places from {md(r.get('unrounded_result'))}")
        else:
            st.markdown(md(ev.message))
        if not compact:
            with st.expander("Request from the model"):
                st.json(ev.args if isinstance(ev.args, (dict, list)) else {"args": str(ev.args)}, expanded=True)


def grade_form(run_name: str, row: dict[str, str], key: str) -> None:
    writing = manager().is_writing(wb.run_path(run_name))
    current = row["manual_grade"].strip().lower()
    with st.form(key=f"form-{key}", border=False):
        grade = st.radio(
            "Grade", wb.GRADE_CHOICES, key=f"grade-{key}", horizontal=True,
            index=wb.GRADE_CHOICES.index(current) if current in wb.GRADE_CHOICES else 0,
            format_func=wb.GRADE_NAMES.get,
        )
        notes = st.text_input("Notes", value=wb.display_text(row["grader_notes"]), key=f"notes-{key}",
                              max_chars=1000, placeholder="Optional, for example: right value, wrong fiscal year")
        saved = st.form_submit_button("Save grade", disabled=writing)
    if writing:
        st.caption("Grading opens when this run has finished.")
    if saved:
        try:
            wb.grade_answer(run_name, row, grade, notes, manager())
        except (GradingError, FileNotFoundError) as exc:
            st.markdown(f":red-badge[Not saved] {md(exc)}")
        else:
            st.toast("Grade saved")
            st.rerun()


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


def runs_view() -> None:
    runs = wb.list_runs()
    running = manager().status().running
    with st.expander("New comparison", expanded=not runs or running):
        new_run_panel()
    progress_panel()
    if not runs:
        empty_state("No runs yet", "Run a comparison above. Results are saved after every answer, so a run "
                                   "that stops part way can be reopened and resumed.")
        return
    names = [r.name for r in runs]
    labels = {r.name: r.label for r in runs}
    if st.session_state["open_run"] not in names:
        st.session_state["open_run"] = names[0]
    # The open run lives in its own key: Streamlit drops a widget's key when the widget is not drawn,
    # and the run must stay open on the Questions and Evidence screens.
    st.session_state["run_select"] = st.session_state["open_run"]

    def picked() -> None:
        st.session_state["open_run"] = st.session_state["run_select"]

    rows = open_rows()
    run_col, *score_cols = st.columns([3, 2, 2], vertical_alignment="bottom")
    with run_col:
        st.selectbox("Run", names, key="run_select", format_func=labels.get, on_change=picked)
    if rows is not None:
        run_detail(st.session_state["open_run"], rows, score_cols)


def new_run_panel() -> None:
    mgr = manager()
    qset: wb.QuestionSet | None = st.session_state.get("qset")
    with st.container(border=False):
        left, right = st.columns(2, gap="large")
        with left:
            if qset is None or not qset.usable:
                st.markdown("**No validated question set.**")
                st.caption("Load and check your question CSV on the Questions screen first.")
                count = 0
            else:
                n = len(qset.questions)
                st.markdown(f"**{n} questions** from {md(qset.source)}")
                count = st.number_input("Questions to run", 1, n, n, key=f"run_count-{qset.sha256[:12]}",
                                        help="Run a few first to check your settings and quota. "
                                             "Resume the run later to add the rest.")
            backend = st.segmented_control(
                "Model service", ("gemini", "ollama"), key="run_backend", default="gemini", required=True,
                format_func={"gemini": "Gemini", "ollama": "Ollama (local)"}.get,
            )
        with right:
            checks = wb.preflight(backend)
            for name, ok, detail in checks:
                c1, c2 = st.columns([2, 3])
                c1.markdown(f"**{name}**")
                c2.markdown(f":{'blue' if ok else 'red'}-badge[{'Ready' if ok else 'Missing'}] {md(detail)}")
        running = mgr.status().running
        ready = count > 0 and all(ok for _, ok, _ in checks) and not running
        if st.button("Run comparison", type="primary", disabled=not ready, key="run_start"):
            out = wb.new_results_path()
            if mgr.start(list(qset.questions)[: int(count)], out, backend):
                st.session_state["open_run"] = out.name
                st.session_state["watching"] = True
                st.rerun()
            else:
                st.markdown(":orange-badge[Busy] A comparison is already running.")
        st.caption("Runs Model alone first, then With MCP tools, one question at a time, with the same model "
                   "and settings. Each answer is saved as soon as it arrives.")


def progress_panel() -> None:
    status = manager().status()
    run_every = 2 if status.running else None

    @st.fragment(run_every=run_every)
    def panel() -> None:
        s = manager().status()
        if s.running:
            st.session_state["watching"] = True
            with st.container(border=True):
                if s.mode:
                    st.markdown(f"**{wb.MODE_NAMES[s.mode]}**" + (f" · {md(s.model)}" if s.model else ""))
                    st.progress(min(s.number / max(s.total, 1), 1.0), text=f"Question {s.number} of {s.total}")
                    st.caption(f"Working on {md(s.question_id)} · results file `{s.results_name}`")
                else:
                    st.caption("Starting the run")
                if s.stop_requested:
                    st.caption("Stopping after this question.")
                elif st.button("Stop after this question", key="run_stop"):
                    manager().request_stop()
                    st.rerun(scope="fragment")
            return
        if st.session_state.get("watching"):
            st.session_state["watching"] = False
            st.rerun(scope="app")  # Refresh the run list and scores once the run ends.
        if s.state in ("finished", "stopped", "failed"):
            color = {"finished": "blue", "stopped": "orange", "failed": "red"}[s.state]
            st.markdown(f":{color}-badge[{s.state.title()}] {md(s.message)}")

    panel()


def run_detail(name: str, rows: list[dict[str, str]], score_cols: list[Any]) -> None:
    mgr = manager()
    writing = mgr.is_writing(wb.run_path(name))
    first = rows[0] if rows else {}
    if not rows:
        st.caption("This run has no answers yet.")
        return

    cards = wb.score_cards(rows, name)
    for col, card in zip(score_cols, cards):
        with col:
            st.metric(card["title"], card["score"], border=True)
    graded = wb.graded_count(rows)
    st.progress(graded / len(rows), text=f"{graded} of {len(rows)} answers graded")
    for card in cards:
        c = card["counts"]
        counts = (f" · Correct {c['correct']} · Incorrect {c['incorrect']} · Partial {c['partial']} · "
                  f"No answer {c['no_answer']}") if card["graded"] else ""
        st.caption(f"{card['title']}: {card['note']}{counts}")
    model = " · ".join(x for x in (first.get("backend"), first.get("model"), first.get("model_version")) if x)
    st.caption(f"Run `{first.get('run_id', '')}` · {md(model)}. Scores read — until every answer in a mode "
               "is graded.")

    qset: wb.QuestionSet | None = st.session_state.get("qset")
    missing_or_errors = any(r["error"] for r in rows) or len(rows) < 2 * len({r["question_id"] for r in rows})
    if missing_or_errors and not writing:
        backend = first.get("backend", "")
        can_resume = (qset is not None and qset.usable and wb.same_questions(rows, qset.questions)
                      and backend in ("gemini", "ollama"))
        if st.button("Resume this run", key="run_resume", disabled=not can_resume or mgr.status().running):
            ids = {r["question_id"] for r in rows}
            questions = [q for q in qset.questions if q.question_id in ids]
            if mgr.start(questions, wb.run_path(name), backend):
                st.session_state["watching"] = True
                st.rerun()
        if not can_resume:
            st.caption("To resume, load the same question CSV on the Questions screen.")

    view = st.segmented_control("View", ("Side by side", "Blind grading"), key="run_view",
                                default="Side by side", required=True)
    if view == "Blind grading":
        blind_grading(name, rows)
    else:
        review_desk(name, rows)


def review_desk(name: str, rows: list[dict[str, str]]) -> None:
    """The question list on the left; the open question, both answers and their grades on the right."""
    pairs = wb.pair_rows(rows)
    list_col, detail_col = st.columns([2, 3], gap="large")
    with list_col:
        counts = {f: len(wb.filter_pairs(pairs, f)) for f in wb.DESK_FILTERS}
        which = st.segmented_control(
            "Show", wb.DESK_FILTERS, key="desk_filter", default="all", required=True,
            format_func=lambda f: f"{wb.DESK_FILTER_NAMES[f]} {counts[f]}", label_visibility="collapsed",
        )
        shown = wb.filter_pairs(pairs, which)
        if shown:
            focus([p.question_id for p in shown])
            pick_table(wb.desk_rows(shown), [p.question_id for p in shown], f"desk-{name}")
            st.caption("Grades: Model alone and With tools. Facts: what the SEC lookup found for the tools "
                       "answer (OK, AMBIGUOUS, MISSING or ERROR).")
    with detail_col:
        if not shown:
            empty_state("Nothing here", "Every answer is graded." if which == "to_grade"
                        else "No answer has an error or an evidence flag.")
            return
        ids = [p.question_id for p in shown]
        qid = focus(ids)
        step_buttons(ids, f"desk-{name}", extra=("Next to grade", wb.next_to_grade(pairs, qid)))
        pair = next(p for p in shown if p.question_id == qid)
        st.caption(f"{pair.question_id} · {pair.question_type.title()}")
        st.markdown(f"### {md(pair.question)}")
        with st.expander("Reference answer (for the reviewer)"):
            st.markdown(md(pair.correct_answer) + (f" · {md(pair.answer_unit)}" if pair.answer_unit else ""))
        st.caption("This view shows which mode gave each answer. Use Blind grading first if you want to grade "
                   "without knowing.")
        cols = st.columns(2, gap="medium")
        for col, mode in zip(cols, MODES):
            with col, st.container(border=True):
                st.markdown(f"**{wb.MODE_NAMES[mode]}**")
                row = pair.rows.get(mode)
                if row is None:
                    st.caption("Not run yet.")
                    continue
                answer_block(row)
                tool_use_caption(row)
                if mode == "tools":
                    evidence_summary(row)
                grade_form(name, row, f"{name}-{qid}-{mode}")


def evidence_summary(row: dict[str, str]) -> None:
    """One line per tool call under the tools answer, with a way to open the full evidence."""
    items, problem = wb.evidence_for(row)
    if problem or not items:
        return
    for ev, line in zip(items, wb.evidence_rows(items)):
        color = EVIDENCE_COLOR[ev.kind]
        first = line["Metric"] or line["Tool"]
        what = " · ".join(x for x in (first, line["Value"]) if x)
        st.markdown(f":{color}-badge[{line['Status']}] {md(what)}")

    def open_evidence() -> None:
        st.session_state["view"] = "Evidence"
        st.session_state["ev_mode"] = "tools"

    st.button("Open the evidence", key=f"ev-open-{row['question_id']}", on_click=open_evidence)


def blind_grading(name: str, rows: list[dict[str, str]]) -> None:
    order = wb.blind_order(rows)
    st.caption("Answers from both modes in a shuffled order, without saying which mode gave them. "
               "Only the final answer line is shown, as on the CLI grading sheet.")
    key = f"blind-{name}"
    st.session_state.setdefault(key, 0)
    i = st.session_state[key] % len(order)
    ungraded = sum(not r["manual_grade"].strip() for r in rows)
    left, prev, nxt = st.columns([6, 1, 1], vertical_alignment="bottom")
    left.markdown(f"**Answer {i + 1} of {len(order)}** · {ungraded} not graded")

    def step(delta: int) -> None:
        st.session_state[key] = (st.session_state[key] + delta) % len(order)

    prev.button("Previous", key=f"{key}-prev", on_click=step, args=(-1,), width="stretch")
    nxt.button("Next", key=f"{key}-next", on_click=step, args=(1,), width="stretch")
    row = order[i]
    with st.container(border=True):
        st.caption(row["question_id"])
        st.markdown(f"### {md(row['question'])}")
        st.markdown(f"**Reference answer:** {md(row['correct_answer'])}"
                    + (f" · {md(row['answer_unit'])}" if row["answer_unit"] else ""))
        if row["error"]:
            answer_panel("Answer", "Run error: no answer")
        else:
            answer_panel("Answer", wb.display_text(row["final_answer"]) or "No FINAL ANSWER line")
        grade_form(name, row, f"{key}-{row['question_id']}-{row['mode']}")


# ---------------------------------------------------------------------------
# Evidence
# ---------------------------------------------------------------------------


def evidence_view() -> None:
    rows = open_rows()
    if rows is None:
        empty_state("No run open", "Open a run on the Runs screen to inspect the tool calls and SEC sources "
                                   "behind its answers.")
        return
    if not rows:
        empty_state("No answers yet", "This run has not saved any answers yet.")
        return
    pairs = wb.pair_rows(rows)
    ids = [p.question_id for p in pairs]
    list_col, detail_col = st.columns([2, 3], gap="large")
    with list_col:
        st.caption(f"Run `{rows[0]['run_id']}` · `{st.session_state['open_run']}`")
        focus(ids)
        pick_table([{"ID": p.question_id, "Facts": wb.fact_status(p.rows.get("tools")),
                     "Question": " ".join(p.question.split())[:70]} for p in pairs], ids, "ev_table")
    with detail_col:
        step_buttons(ids, "ev_step")
        qid = focus(ids)
        pair = next(p for p in pairs if p.question_id == qid)
        mode = st.segmented_control("Mode", MODES, key="ev_mode", default="tools", required=True,
                                    format_func=wb.MODE_NAMES.get)
        st.markdown(f"### {md(pair.question)}")
        row = pair.rows.get(mode)
        if row is None:
            st.caption("This mode has not answered this question yet.")
            return
        answer_block(row)
        tool_use_caption(row)
        if mode == "baseline":
            empty_state("No tools in this mode", "The model answered alone, so there are no tool calls or "
                                                 "sources to check.")
            return
        items, problem = wb.evidence_for(row)
        if items and not problem:
            st.dataframe(wb.evidence_rows(items), hide_index=True, width="stretch")
        evidence_list(row)


# ---------------------------------------------------------------------------
# Launcher
# ---------------------------------------------------------------------------


def launch() -> None:
    """`finmcp-app`: start Streamlit on 127.0.0.1 only, with usage statistics off."""
    from streamlit.web import cli as stcli

    sys.argv = [
        "streamlit", "run", str(Path(__file__).resolve()),
        "--server.address", "127.0.0.1",
        "--server.headless", "true",
        "--browser.serverAddress", "127.0.0.1",
        "--browser.gatherUsageStats", "false",
        "--server.enableStaticServing", "true",  # The bundled IBM Plex fonts in static/fonts.
    ]
    sys.exit(stcli.main())


if __name__ == "__main__":
    render()
