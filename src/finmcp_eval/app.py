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
SLATE = "#5F6B73"  # Small labels: 5.1:1 on ivory.
GRADE_KEYS = {"correct": "1", "incorrect": "2", "partial": "3", "no_answer": "4"}
LOCAL_ADDRESSES = {"127.0.0.1", "localhost", "::1"}
VIEWS = ("Questions", "Runs", "Evidence")
STATUS_BADGE = {"Complete": ("Answered", "blue"), "No final answer": ("No final answer", "orange"),
                "Error": ("Error", "red")}
EVIDENCE_COLOR = {"selected": "blue", "ambiguous": "orange", "missing": "gray", "error": "red",
                  "calculated": "green"}
# Cell values in the question lists that get a color: grades and evidence markers.
CELL_TONE = {"Correct": "good", "Incorrect": "bad", "Partial": "mid", "No answer": "mid",
             "MISSING": "quiet", "ERROR": "bad", "AMBIGUOUS": "mid"}

# Layout only: less empty space at the top, and the question lists, which wrap the full question text
# and keep two lines per row on a phone instead of a table that scrolls sideways. No fonts or files are
# loaded from anywhere.
PAGE_CSS = f"""<style>
[data-testid="stMainBlockContainer"] {{ padding-top: 2.25rem; padding-bottom: 3rem; }}
[data-testid="stHeader"] {{ background: transparent; }}
.fe-row {{ display: grid; grid-template-columns: var(--cols); gap: .1rem 1.1rem; align-items: baseline;
  padding: .45rem .6rem; border-radius: 6px; color: {INK}; font-size: .9rem; line-height: 1.35; }}
.fe-row .fe-id, .fe-row .fe-mono {{ font-family: 'IBM Plex Mono', monospace; font-size: .78rem; color: {SLATE}; }}
.fe-row .fe-q {{ grid-column: 2 / -1; overflow-wrap: anywhere; }}
.fe-row .fe-c {{ grid-row: 2; font-size: .8rem; }}
.fe-row .fe-lab {{ color: {SLATE}; margin-right: .3rem; }}
.fe-row.fe-on {{ background: #E1EBE9; }}
.fe-good {{ color: #3B6563; }} .fe-bad {{ color: #A65343 !important; }} .fe-mid {{ color: #8A6A35 !important; }}
.fe-quiet {{ color: {SLATE}; }}
div[class*="st-key-pick-"] {{ position: relative; }}
div[class*="st-key-pick-"] [data-testid="stElementContainer"]:has(.stButton) {{
  position: absolute; inset: 0; z-index: 2; margin: 0; }}
div[class*="st-key-pick-"] .stButton, div[class*="st-key-pick-"] .stButton button {{
  width: 100%; height: 100%; min-height: 0; }}
div[class*="st-key-pick-"] .stButton button {{ opacity: 0; cursor: pointer; }}
div[class*="st-key-pick-"]:hover .fe-row {{ background: #EAF0EE; }}
div[class*="st-key-pick-"]:hover .fe-row.fe-on {{ background: #E1EBE9; }}
div[class*="st-key-pick-"]:has(button:focus-visible) .fe-row {{ outline: 2px solid #3B6563; }}
div[class*="st-key-grades-"] > div {{ flex: 1 1 0 !important; min-width: 0; }}
.st-key-run-bar > div:has([data-testid="stProgress"]) {{ flex: 1 1 14rem !important; }}
@media (max-width: 640px) {{ .fe-row {{ grid-template-columns: var(--phone); column-gap: .8rem; }} }}
.fe-rule {{ border: 0; border-top: 1px solid #DCD5C6; margin: .25rem 0 .5rem; }}
</style>"""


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
    """A small label over the answer in large figures. Text is HTML-escaped; it is shown, never interpreted."""
    size = "1.9rem" if large else "1.1rem"
    st.html(
        f'<div style="color:{INK};">'
        f'<div style="color:{SLATE};font-size:0.8rem;">{html.escape(label)}</div>'
        f'<div style="font-family:\'IBM Plex Mono\',monospace;font-size:{size};line-height:1.2;margin-top:2px;'
        f'white-space:pre-wrap;overflow-wrap:anywhere;">{html.escape(text)}</div></div>'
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


def pick_list(rows: list[dict[str, str]], ids: list[str], key: str, *,
              headings: dict[str, str] | None = None) -> None:
    """The question list: one row per question, with the full question text on its first line and the
    short columns (grades, evidence) on the second, each with its heading. Click a row to open it.
    All text is HTML-escaped; it is shown, never interpreted.
    """
    headings = headings or {}
    current = st.session_state.get("focus_q")
    extra = [c for c in (rows[0] if rows else {}) if c not in ("ID", "Question")]
    # Wide screens line the second-line cells up; a phone packs them so nothing runs off the edge.
    style = (f"--cols: 2.6rem repeat({len(extra)}, minmax(6.6rem, max-content)) 1fr; "
             f"--phone: 2.2rem repeat({len(extra)}, max-content) 1fr")

    def cells(row: dict[str, str]) -> str:
        out = [f'<span class="fe-id">{html.escape(row["ID"])}</span>',
               f'<span class="fe-q">{html.escape(row["Question"])}</span>']
        for i, col in enumerate(extra):
            value = row[col] or ""
            tone = CELL_TONE.get(value) or ("good" if value.endswith(" OK") else "")
            classes = " ".join(c for c in ("fe-c", f"fe-{tone}" if tone else "",
                                           "fe-mono" if col == "Facts" else "") if c)
            label = "" if col == "Facts" else f'<span class="fe-lab">{html.escape(headings.get(col, col))}</span>'
            out.append(f'<span class="{classes}" style="grid-column: {i + 2}">{label}{html.escape(value)}</span>')
        return "".join(out)

    def chosen(qid: str) -> None:
        st.session_state["focus_q"] = qid

    with st.container(gap=None):
        for qid, row in zip(ids, rows):
            slug = re.sub(r"[^A-Za-z0-9_-]", "_", f"{key}-{qid}")
            with st.container(key=f"pick-{slug}", gap=None):
                st.html(f'<div class="fe-row{" fe-on" if qid == current else ""}" style="{style}">'
                        + cells(row) + "</div>")
                st.button(f"Open {qid}", key=f"open-{slug}", on_click=chosen, args=(qid,), type="tertiary")


def rule() -> None:
    """A thin line, with less space around it than st.divider."""
    st.html('<hr class="fe-rule">')


def step_buttons(ids: list[str], key: str, *, extra: tuple[str, str | None] | None = None) -> None:
    """Previous and Next through `ids` (arrow keys), plus an optional (label, target) button such as
    Next to grade (N)."""
    current = focus(ids)

    def step(delta: int) -> None:
        i = ids.index(current) if current in ids else 0
        set_focus(ids[(i + delta) % len(ids)])

    # A horizontal container keeps Previous and Next side by side on a phone, where columns stack.
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center", width="content"):
        st.button("Previous", key=f"{key}-prev", on_click=step, args=(-1,), type="tertiary", shortcut="Left")
        st.button("Next", key=f"{key}-next", on_click=step, args=(1,), type="tertiary", shortcut="Right")
        if extra:
            label, target = extra
            st.button(label, key=f"{key}-extra", on_click=set_focus, args=(target,), type="primary",
                      disabled=target is None, shortcut="N")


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

    st.html(PAGE_CSS)
    st.session_state.setdefault("view", "Questions")
    st.session_state.setdefault("open_run", "")

    name_col, nav_col, info_col = st.columns([2, 4, 3], vertical_alignment="center")
    name_col.markdown("#### FinMCP Eval")
    with nav_col:
        st.segmented_control("Screen", VIEWS, key="view", required=True, label_visibility="collapsed")
    info_col.caption("Local only · 127.0.0.1", text_alignment="right",
                     help="Compare one model on FinanceBench lookup and calculation questions, alone and "
                          "with an SEC XBRL facts lookup and a calculator. Check each figure, trace its "
                          "source, and grade by hand. The app serves on 127.0.0.1 only.")
    rule()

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
        pick_list(
            [{"ID": q.question_id, "Question": " ".join(q.question.split()), "Type": q.question_type.title(),
              "Year": ", ".join(map(str, q.fiscal_years))} for q in shown],
            [q.question_id for q in shown], "q_table",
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
    if status != "Complete":  # A normal answer needs no badge; only a missing line or an error gets one.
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


def apply_grade(run_name: str, row: dict[str, str], grade: str, *, after: tuple[str, Any] | None = None,
                where: str = "") -> None:
    """Save one grade (a second click on the same grade clears it) and remember it for Undo.

    `after` says what to open next: ("focus", question_id) on the review desk, or ("blind", index).
    `where` names the answer in the saved note; blind grading passes a name that hides the mode. The note
    is tied to the view it was made in, so a side-by-side note (which names the mode) never shows in blind
    grading.
    """
    view = "blind" if after and after[0] == "blind" else "desk"
    current = row["manual_grade"].strip().lower()
    new = "" if grade == current else grade
    try:
        wb.grade_answer(run_name, row, new, row["grader_notes"], manager())
    except (GradingError, FileNotFoundError) as exc:
        st.session_state["grade_note"] = {"run": run_name, "view": view, "text": f"Not saved: {exc}", "undo": None}
        return
    undo = {"row": {k: row[k] for k in ("run_id", "question_id", "mode")}, "grade": current,
            "notes": row["grader_notes"], "focus": st.session_state.get("focus_q"),
            "blind": st.session_state.get(f"blind-{run_name}")}
    text = f"Cleared the grade for {where}." if not new else f"Saved {wb.GRADE_NAMES[new]} for {where}."
    if after and new:
        kind, target = after
        if kind == "focus" and target:
            set_focus(target)
            text += f" Now on {target}."
        elif kind == "blind" and target is not None:
            st.session_state[f"blind-{run_name}"] = target
    st.session_state["grade_note"] = {"run": run_name, "view": view, "text": text, "undo": undo}


def undo_grade(run_name: str) -> None:
    note = st.session_state.get("grade_note") or {}
    undo = note.get("undo")
    if not undo:
        return
    try:
        wb.grade_answer(run_name, undo["row"], undo["grade"], undo["notes"], manager())
    except (GradingError, FileNotFoundError) as exc:
        st.session_state["grade_note"] = {"run": run_name, "view": note.get("view"), "text": f"Undo failed: {exc}",
                                          "undo": None}
        return
    if undo["focus"]:
        set_focus(undo["focus"])
    if undo["blind"] is not None:
        st.session_state[f"blind-{run_name}"] = undo["blind"]
    st.session_state["grade_note"] = {"run": run_name, "view": note.get("view"),
                                      "text": "Undone. The grade is back as it was.", "undo": None}


def grade_notice(run_name: str, view: str) -> None:
    """The line under the question after a grade: what was saved, with Undo (U)."""
    note = st.session_state.get("grade_note")
    if not note or note.get("run") != run_name or note.get("view") != view:
        return
    text_col, undo_col = st.columns([5, 1], vertical_alignment="center")
    text_col.caption(md(note["text"]))
    if note.get("undo"):
        undo_col.button("Undo", key="grade-undo", on_click=undo_grade, args=(run_name,), shortcut="U",
                        width="stretch")


def grade_buttons(run_name: str, row: dict[str, str], key: str, *, keys: bool, after: tuple[str, Any] | None,
                  where: str) -> None:
    """Four grade buttons that save at once. With `keys`, 1 to 4 press them."""
    writing = manager().is_writing(wb.run_path(run_name))
    current = row["manual_grade"].strip().lower()
    grades = wb.GRADE_CHOICES[1:]
    # Two rows of two in horizontal containers, which stay two by two on a phone.
    for n, pair in enumerate((grades[:2], grades[2:])):
        with st.container(horizontal=True, key=f"grades-{re.sub(r'[^A-Za-z0-9_-]', '_', key)}-{n}"):
            for grade in pair:
                st.button(
                    wb.GRADE_NAMES[grade], key=f"grade-{key}-{grade}",
                    type="primary" if grade == current else "secondary",
                    on_click=apply_grade, args=(run_name, row, grade), kwargs={"after": after, "where": where},
                    disabled=writing, width="stretch", shortcut=GRADE_KEYS[grade] if keys and not writing else None,
                )
    if writing:
        st.caption("Grading opens when this run has finished.")


def notes_editor(run_name: str, row: dict[str, str], key: str) -> None:
    """Quick notes and a typed note, saved to grader_notes as soon as they change. The grade is kept."""
    writing = manager().is_writing(wb.run_path(run_name))
    tags, free = wb.split_notes(row["grader_notes"])

    def save() -> None:
        notes = wb.join_notes(st.session_state.get(f"tags-{key}") or [], st.session_state.get(f"notes-{key}", ""))
        try:
            wb.grade_answer(run_name, row, row["manual_grade"], notes, manager())
        except (GradingError, FileNotFoundError) as exc:
            st.session_state["grade_note"] = {"run": run_name, "view": "", "text": f"Note not saved: {exc}",
                                              "undo": None}

    st.pills("Note", wb.QUICK_NOTES, selection_mode="multi", default=tags, key=f"tags-{key}", on_change=save,
             disabled=writing, wrap=True)
    st.text_input("Note", value=free, key=f"notes-{key}", on_change=save, max_chars=900, disabled=writing,
                  placeholder="Type a note, or tap one above", label_visibility="collapsed")


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


def runs_view() -> None:
    runs = wb.list_runs()
    running = manager().status().running
    if not runs or running:  # Otherwise New comparison is a button in the run's top row.
        with st.expander("New comparison", expanded=True):
            new_run_panel()
    progress_panel()
    if not runs:
        empty_state("No runs yet", "Run a comparison above. Results are saved after every answer, so a run "
                                   "that stops part way can be reopened and resumed.")
        return
    names = [r.name for r in runs]
    if st.session_state["open_run"] not in names:
        st.session_state["open_run"] = names[0]
    rows = open_rows()
    if rows is not None:
        run_detail(st.session_state["open_run"], rows, {r.name: r.label for r in runs}, new_button=not running)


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


def run_picker(name: str, labels: dict[str, str]) -> None:
    """Pick another run. The open run lives in its own key: Streamlit drops a widget's key when the widget
    is not drawn, and the run must stay open on the Questions and Evidence screens."""
    st.session_state["run_select"] = st.session_state["open_run"]

    def picked() -> None:
        st.session_state["open_run"] = st.session_state["run_select"]

    st.selectbox("Run", list(labels), key="run_select", format_func=labels.get, on_change=picked)


def run_detail(name: str, rows: list[dict[str, str]], labels: dict[str, str], *, new_button: bool = True) -> None:
    """The run's top row (scores, answers graded, view, run details, New comparison), then the desk."""
    mgr = manager()
    writing = mgr.is_writing(wb.run_path(name))
    first = rows[0] if rows else {}
    # In blind grading, per-mode scores and counts would change as each grade is saved and give the
    # mode away, so only the overall count is shown there.
    blind = st.session_state.get("run_view") == "Blind grading"
    cards = wb.score_cards(rows, name) if rows else []

    with st.container(horizontal=True, vertical_alignment="bottom", gap="medium", key="run-bar"):
        if not blind:
            for card in cards:
                st.metric(card["title"], card["score"], border=False, width="content")
        if rows:
            graded = wb.graded_count(rows)
            st.progress(graded / len(rows), text=f"{graded} of {len(rows)} answers graded")
        view = st.segmented_control(
            "View", ("Side by side", "Blind grading"), key="run_view", default="Side by side", required=True,
            label_visibility="collapsed",
            help="Side by side shows which mode gave each answer. Grade in Blind grading first to grade "
                 "without knowing.",
        )
        with st.popover("Run details", type="tertiary"):
            run_picker(name, labels)
            model = " · ".join(x for x in (first.get("backend"), first.get("model"), first.get("model_version"))
                               if x)
            if first:
                st.caption(f"Run `{first.get('run_id', '')}` · {md(model)}")
            for card in [] if blind else cards:
                c = card["counts"]
                counts = (f" · Correct {c['correct']} · Incorrect {c['incorrect']} · Partial {c['partial']} · "
                          f"No answer {c['no_answer']}") if card["graded"] else ""
                st.caption(f"{card['title']}: {card['note']}{counts}")
            if not blind:
                st.caption("Scores read — until every answer in a mode is graded.")
        if new_button:
            with st.popover("New comparison", type="tertiary"):
                new_run_panel()

    if not rows:
        st.caption("This run has no answers yet.")
        return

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

    rule()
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
            pick_list(wb.desk_rows(shown), [p.question_id for p in shown], f"desk-{name}",
                      headings={"Model alone": "Alone", "With tools": "Tools"})
    with detail_col:
        if not shown:
            empty_state("Nothing here", "Every answer is graded." if which == "to_grade"
                        else "No answer has an error or an evidence flag.")
            return
        ids = [p.question_id for p in shown]
        qid = focus(ids)
        pair = next(p for p in shown if p.question_id == qid)
        with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
            st.caption(f"{pair.question_id} · {pair.question_type.title()}", width="content")
            step_buttons(ids, f"desk-{name}", extra=("Next to grade", wb.next_to_grade(pairs, qid)))
        st.markdown(f"### {md(pair.question)}")
        st.markdown(f":gray[Reference, not sent to the model]&nbsp;&nbsp;`{wb.display_text(pair.correct_answer)}"
                    + (f" {wb.display_text(pair.answer_unit)}" if pair.answer_unit else "") + "`"
                    if "`" not in pair.correct_answer + pair.answer_unit else
                    f"Reference, not sent to the model: {md(pair.correct_answer)} {md(pair.answer_unit)}")
        grade_notice(name, "desk")
        # The grade keys act on the answer still to grade, or on Model alone once both are graded.
        active = wb.active_mode(pair) or next((m for m in MODES if m in pair.rows), None)
        cols = st.columns(2, gap="large")
        for col, mode in zip(cols, MODES):
            with col:
                row = pair.rows.get(mode)
                with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="bottom"):
                    st.markdown(f"**{wb.MODE_NAMES[mode]}**", width="content")
                    if row is not None and mode == "tools" and not row["error"]:
                        n = int(row["num_tool_calls"] or 0)
                        st.caption("No tool calls" if n == 0 else f"{n} tool {'call' if n == 1 else 'calls'}",
                                   width="content")
                    elif row is not None and mode == "baseline":
                        st.caption("No tool calls", width="content")
                if row is None:
                    st.caption("Not run yet.")
                    continue
                answer_block(row)
                gap = "" if row["error"] else wb.reference_gap(row["final_answer"], pair.correct_answer,
                                                               pair.answer_unit)
                if gap:
                    st.caption(gap if gap != "Matches the reference" else f":green[{gap}]")
                if mode == "tools":
                    evidence_summary(row)
                after = wb.next_to_grade(pairs, qid) if all(
                    r["manual_grade"].strip() or r is row for r in pair.rows.values()) else None
                grade_buttons(name, row, f"{name}-{qid}-{mode}", keys=mode == active,
                              after=("focus", after), where=f"{wb.MODE_NAMES[mode]} on {qid}")
                notes_editor(name, row, f"{name}-{qid}-{mode}")


@st.dialog("Source", width="large")
def fact_dialog(ev: wb.Evidence) -> None:
    """One tool call in full, without leaving the review desk."""
    evidence_card(ev)


def evidence_summary(row: dict[str, str]) -> None:
    """One line per tool call under the tools answer: status, metric, value, and Source to see it in full."""
    items, problem = wb.evidence_for(row)
    if problem or not items:
        return
    for ev, line in zip(items, wb.evidence_rows(items)):
        line_box = st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center",
                                gap="small", wrap=False)
        value = f"`{line['Value']}`" if line["Value"] and "`" not in line["Value"] else md(line["Value"])
        year = ev.result.get("fiscal_year")
        what = (line["Metric"] or line["Tool"]) + (f" FY{year}" if isinstance(year, int) else "")
        line_box.markdown(f":{EVIDENCE_COLOR[ev.kind]}[**{line['Status']}**]&nbsp;&nbsp;{md(what)}&nbsp;&nbsp;{value}",
                          width="stretch")
        if line_box.button("Source", key=f"peek-{row['question_id']}-{ev.number}", type="tertiary"):
            fact_dialog(ev)

    def open_evidence() -> None:
        st.session_state["view"] = "Evidence"
        st.session_state["ev_mode"] = "tools"

    st.button("Open the evidence", key=f"ev-open-{row['question_id']}", on_click=open_evidence, type="tertiary",
              shortcut="E")


def blind_grading(name: str, rows: list[dict[str, str]]) -> None:
    order = wb.blind_order(rows)
    st.caption("Answers from both modes in a shuffled order, without saying which mode gave them. "
               "Only the final answer line is shown, as on the CLI grading sheet.")
    key = f"blind-{name}"
    st.session_state.setdefault(key, 0)
    i = st.session_state[key] % len(order)
    ungraded = sum(not r["manual_grade"].strip() for r in rows)

    def step(delta: int) -> None:
        st.session_state[key] = (st.session_state[key] + delta) % len(order)

    with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
        st.markdown(f"**Answer {i + 1} of {len(order)}** · {ungraded} not graded", width="content")
        with st.container(horizontal=True, width="content"):
            st.button("Previous", key=f"{key}-prev", on_click=step, args=(-1,), type="tertiary", shortcut="Left")
            st.button("Next", key=f"{key}-next", on_click=step, args=(1,), type="tertiary", shortcut="Right")
    row = order[i]
    following = next((j for j in [*range(i + 1, len(order)), *range(i)] if not order[j]["manual_grade"].strip()),
                     None)
    st.caption(row["question_id"])
    st.markdown(f"### {md(row['question'])}")
    st.markdown(f"**Reference answer:** {md(row['correct_answer'])}"
                + (f" · {md(row['answer_unit'])}" if row["answer_unit"] else ""))
    grade_notice(name, "blind")
    if row["error"]:
        answer_panel("Answer", "Run error: no answer")
    else:
        answer_panel("Answer", wb.display_text(row["final_answer"]) or "No FINAL ANSWER line")
        gap = wb.reference_gap(row["final_answer"], row["correct_answer"], row["answer_unit"])
        if gap:
            st.caption(gap)
    # The saved-grade note says "answer N", never the mode, so it can't give the mode away.
    grade_buttons(name, row, f"{key}-{row['question_id']}-{row['mode']}", keys=True,
                  after=("blind", following), where=f"answer {i + 1}")
    notes_editor(name, row, f"{key}-{row['question_id']}-{row['mode']}")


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
        pick_list([{"ID": p.question_id, "Question": " ".join(p.question.split()),
                    "Facts": wb.fact_status(p.rows.get("tools"))} for p in pairs], ids, "ev_table")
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
