"""Blind manual grading and the summary. See GRADING.md for the rubric.

1. `export-grading` writes a shuffled sheet with no mode or tool columns, plus a separate key file.
2. You fill in `manual_grade` (correct / incorrect / partial / no_answer) in the sheet, without opening the key.
3. `merge-grades` copies the grades back into the results CSV using the key.
4. `summarize` prints the run summary (scores stay pending until every answer is graded) and can
   write the same summary as Markdown, with baseline and tools side by side.

The local app (`finmcp-app`) grades one answer at a time with `save_grade`.
"""

from __future__ import annotations

import csv
import math
import random
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from .display import Style, field, table
from .evaluate import MODE_LABELS, answer_status, csv_safe, read_results, write_results_atomic

GRADES = ("correct", "incorrect", "partial", "no_answer")
MAX_NOTES_CHARS = 1000
SHEET_COLUMNS = (
    "grading_id",
    "question_id",
    "question",
    "correct_answer",
    "answer_unit",
    "final_answer",
    "run_note",
    "manual_grade",
    "grader_notes",
)
KEY_COLUMNS = ("grading_id", "run_id", "question_id", "mode")


class GradingError(ValueError):
    pass


def default_paths(results: Path, sheet: Path | None, key: Path | None) -> tuple[Path, Path]:
    return (
        sheet or results.with_name(results.stem + ".grading.csv"),
        key or results.with_name(results.stem + ".grading-key.csv"),
    )


def _run_note(row: dict[str, str]) -> str:
    # Kept generic on purpose: a detailed error could reveal the mode (only tools mode has tool errors).
    if row["error"]:
        return "run error: no answer"
    if not row["final_answer"]:
        return "no FINAL ANSWER line"
    return ""


def export_grading(results: Path, sheet: Path | None = None, key: Path | None = None, *, rng=None) -> int:
    rows = read_results(results)
    sheet, key = default_paths(results, sheet, key)
    for p in (sheet, key):
        if p.exists():
            raise GradingError(f"{p} already exists; merge or move it first so no grading work is overwritten")
    todo = [r for r in rows if not r["manual_grade"].strip()]
    if not todo:
        print("every row already has a manual_grade; nothing to export")
        return 0
    (rng or random.SystemRandom()).shuffle(todo)
    width = len(str(len(todo)))
    sheet_rows, key_rows = [], []
    for n, r in enumerate(todo, start=1):
        gid = f"g{n:0{width}d}"
        sheet_rows.append(
            {
                "grading_id": gid,
                "question_id": r["question_id"],
                "question": r["question"],
                "correct_answer": r["correct_answer"],
                "answer_unit": r["answer_unit"],
                "final_answer": r["final_answer"],
                "run_note": _run_note(r),
                "manual_grade": "",
                "grader_notes": "",
            }
        )
        key_rows.append({"grading_id": gid, "run_id": r["run_id"], "question_id": r["question_id"], "mode": r["mode"]})
    _write_csv(sheet, SHEET_COLUMNS, sheet_rows)
    _write_csv(key, KEY_COLUMNS, key_rows)
    print(f"wrote {len(sheet_rows)} rows to {sheet}\nkey (do not open while grading): {key}")
    return 0


def merge_grades(results: Path, sheet: Path | None = None, key: Path | None = None) -> int:
    rows = read_results(results)
    sheet, key = default_paths(results, sheet, key)
    sheet_rows = _read_csv(sheet, SHEET_COLUMNS)
    key_rows = _read_csv(key, KEY_COLUMNS)
    key_by_id = {k["grading_id"]: k for k in key_rows}
    if {s["grading_id"] for s in sheet_rows} != set(key_by_id) or len(sheet_rows) != len(key_rows):
        raise GradingError("the grading sheet and the key list different grading_ids; were rows added or removed?")

    index = {(r["run_id"], r["question_id"], r["mode"]): r for r in rows}
    problems, updates = [], []
    for s in sheet_rows:
        grade = s["manual_grade"].strip().lower()
        if grade and grade not in GRADES:
            problems.append(f"{s['grading_id']}: manual_grade '{s['manual_grade'][:20]}' is not one of {GRADES}")
            continue
        k = key_by_id[s["grading_id"]]
        target = index.get((k["run_id"], k["question_id"], k["mode"]))
        if target is None:
            problems.append(f"{s['grading_id']}: no matching row in {results}")
            continue
        if grade:
            updates.append((target, grade, s["grader_notes"].strip()))
    if problems:
        raise GradingError("nothing merged:\n  " + "\n  ".join(problems))
    for target, grade, notes in updates:
        target["manual_grade"], target["grader_notes"] = grade, notes
    write_results_atomic(results, rows)
    blank = len(sheet_rows) - len(updates)
    print(f"merged {len(updates)} grades into {results}" + (f"; {blank} rows were left blank" if blank else ""))
    return 0


def save_grade(results: Path, run_id: str, question_id: str, mode: str, grade: str, notes: str) -> None:
    """Set one row's manual_grade and grader_notes. Every other column is left exactly as it was.

    `grade` is one of GRADES, or "" for not graded. Do not call this while a run is still writing
    to the same file: the atomic rewrite would cut it off from the running writer.
    """
    grade = grade.strip().lower()
    if grade and grade not in GRADES:
        raise GradingError(f"grade must be one of {GRADES} or blank")
    notes = " ".join(notes.split())  # One line, so the CSV stays easy to read in a spreadsheet.
    if len(notes) > MAX_NOTES_CHARS:
        raise GradingError(f"grader notes are longer than {MAX_NOTES_CHARS} characters")
    rows = read_results(results)
    matches = [r for r in rows if (r["run_id"], r["question_id"], r["mode"]) == (run_id, question_id, mode)]
    if len(matches) != 1:
        raise GradingError(f"expected one row for {question_id} ({mode}) in {results.name}, found {len(matches)}")
    matches[0]["manual_grade"] = grade
    matches[0]["grader_notes"] = csv_safe(notes)
    write_results_atomic(results, rows)


def mcnemar_exact_p(b: int, c: int) -> float:
    """Two-sided exact McNemar test: a binomial test on the discordant pairs."""
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(b, c) + 1)) / 2**n
    return min(1.0, 2 * tail)


MODE_HEADINGS = {"baseline": "Model alone", "tools": "Model with MCP tools"}
GRADE_LABELS = {"correct": "Correct", "incorrect": "Incorrect", "partial": "Partial", "no_answer": "No answer", "": "Pending"}
PENDING_NOTE = "Scores are pending until every answer is hand-graded."
BLIND_NOTE = (
    "This table shows which mode gave each answer. Grade from the blind sheet "
    "(`finmcp-eval export-grading`) before reading it."
)


def summarize(results: Path, coverage: Path | None = None, *, markdown: Path | None = None) -> int:
    rows = read_results(results)
    bad = [r for r in rows if r["manual_grade"].strip() and r["manual_grade"].strip().lower() not in GRADES]
    if bad:
        raise GradingError(f"{len(bad)} rows have a manual_grade that is not one of {GRADES}")
    dupes = [k for k, n in Counter((r["question_id"], r["mode"]) for r in rows).items() if n > 1]
    if dupes:
        raise GradingError(f"{results} has more than one row for {dupes[:3]}")
    summary = build_summary(rows, results, coverage_line(coverage) if coverage else None)
    print(terminal_summary(summary, Style.for_stream(sys.stdout)))
    if markdown:
        markdown.parent.mkdir(parents=True, exist_ok=True)
        markdown.write_text(markdown_summary(summary), encoding="utf-8")
        print(f"\nMarkdown summary: {markdown}")
    return 0


def build_summary(rows: list[dict[str, str]], results: Path, coverage_text: str | None = None) -> dict[str, Any]:
    """Every number the terminal and Markdown summaries show, computed once."""
    grade = {(r["question_id"], r["mode"]): r["manual_grade"].strip().lower() for r in rows}
    modes: dict[str, dict[str, Any]] = {}
    for mode in ("baseline", "tools"):
        mode_rows = [r for r in rows if r["mode"] == mode]
        if not mode_rows:
            continue
        c = Counter(r["manual_grade"].strip().lower() for r in mode_rows)
        ok_rows = [r for r in mode_rows if not r["error"]]
        modes[mode] = {
            "total": len(mode_rows),
            "correct": c["correct"],
            "incorrect": c["incorrect"],
            "partial": c["partial"],
            "no_answer": c["no_answer"],
            "ungraded": c[""],
            "errors": sum(bool(r["error"]) for r in mode_rows),
            "used_tools": sum(r["used_tools"] == "true" for r in ok_rows),
            "tool_calls": sum(int(r["num_tool_calls"] or 0) for r in ok_rows),
            "answered": len(ok_rows),
        }

    paired = None
    both = sorted(q for (q, m), g in grade.items() if m == "baseline" and g and grade.get((q, "tools")))
    if both:
        cell = Counter((grade[(q, "baseline")] == "correct", grade[(q, "tools")] == "correct") for q in both)
        b, c = cell[(True, False)], cell[(False, True)]
        paired = {
            "n": len(both),
            "both": cell[(True, True)],
            "baseline_only": b,
            "tools_only": c,
            "neither": cell[(False, False)],
            "p": mcnemar_exact_p(b, c),
        }

    by_question: dict[str, dict[str, dict[str, str]]] = {}
    for r in rows:
        by_question.setdefault(r["question_id"], {})[r["mode"]] = r
    first = rows[0] if rows else {}
    return {
        "results": results,
        "modes": modes,
        "paired": paired,
        "questions": by_question,
        "pending": any(m["ungraded"] for m in modes.values()),
        "run": {
            "run_id": first.get("run_id", ""),
            "backend": first.get("backend", ""),
            "model": first.get("model", ""),
            "model_version": first.get("model_version", ""),
            "settings": first.get("settings", ""),
            "run_date": first.get("run_date", ""),
        },
        "coverage": coverage_text,
    }


def score(m: dict[str, Any]) -> str:
    """`correct / total` once every answer in the mode is graded; a dash until then."""
    return f"{'—' if m['ungraded'] else m['correct']} / {m['total']}"


def _paired_sentence(p: dict[str, Any]) -> str:
    return (
        f"Tools fixed {p['tools_only']} and broke {p['baseline_only']}. "
        f"Exact McNemar p = {p['p']:.3f} (a note, not the headline; with 30 questions "
        "a difference of 2 or 3 is likely noise)."
    )


def _tool_use_sentence(m: dict[str, Any]) -> str:
    return (
        f"Tools mode called a tool on {m['used_tools']} of {m['answered']} questions "
        f"({m['tool_calls']} calls in all)."
    )


def terminal_summary(summary: dict[str, Any], style: Style) -> str:
    modes, run = summary["modes"], summary["run"]
    heads = [MODE_HEADINGS[m] for m in modes]
    w = max((len(h) for h in heads), default=0)
    sw = max((len(score(m)) for m in modes.values()), default=0)
    out = [style.title("FinMCP Eval · Run summary"), ""]
    for mode, m in modes.items():
        note = f"   {m['ungraded']} of {m['total']} answers not graded yet" if m["ungraded"] else ""
        out.append(f"{MODE_HEADINGS[mode].ljust(w)}  {score(m).rjust(sw)}{style.note(note)}")
    if summary["pending"]:
        out += ["", PENDING_NOTE]

    out += ["", style.title("Grades")]
    rows = [
        ("Correct", *(m["correct"] for m in modes.values())),
        ("Incorrect", *(m["incorrect"] for m in modes.values())),
        ("Partial", *(m["partial"] for m in modes.values())),
        ("No answer", *(m["no_answer"] for m in modes.values())),
        ("Not graded yet", *(m["ungraded"] for m in modes.values())),
        ("Run errors", *(m["errors"] for m in modes.values())),
    ]
    out.append(table(style, ("", *heads), rows, right=range(1, len(heads) + 1)))

    p = summary["paired"]
    if p:
        out += ["", style.title(f"Paired results · {p['n']} questions graded in both modes")]
        out.append(
            table(
                style,
                ("", "Tools correct", "Tools not correct"),
                [("Baseline correct", p["both"], p["baseline_only"]),
                 ("Baseline not correct", p["tools_only"], p["neither"])],
                right=(1, 2),
            )
        )
        out.append(_paired_sentence(p))

    out += ["", style.title("Run")]
    model = " · ".join(x for x in (run["backend"], run["model"], run["model_version"]) if x)
    out.append(field(style, "Run ID", run["run_id"]))
    out.append(field(style, "Model", model))
    out.append(field(style, "Results", summary["results"]))
    if "tools" in modes and modes["tools"]["answered"]:
        out.append(field(style, "Tool use", _tool_use_sentence(modes["tools"])))
    errors = sum(m["errors"] for m in modes.values())
    if errors:
        out.append(field(style, "Errors", f"{errors} {'row' if errors == 1 else 'rows'}; rerun `finmcp-eval run` with the same --out to retry."))
    if summary["coverage"]:
        out.append(field(style, "Coverage", summary["coverage"]))

    out += ["", style.title("Questions")]
    q_rows = []
    for qid, by_mode in summary["questions"].items():
        for mode in modes:
            r = by_mode.get(mode)
            if r is not None:
                q_rows.append((qid, MODE_LABELS[mode], answer_status(r), GRADE_LABELS[r["manual_grade"].strip().lower()]))
    out.append(table(style, ("Question", "Mode", "Answer status", "Manual grade"), q_rows))
    return "\n".join(out)


def _md(text: Any, limit: int = 80) -> str:
    """One Markdown table cell: one line, pipes escaped, long text shortened."""
    t = " ".join(str(text).split())
    if len(t) > limit:
        t = t[: limit - 1].rstrip() + "…"
    return t.replace("\\", "\\\\").replace("|", "\\|") or "—"


def _answer_cell(r: dict[str, str] | None) -> str:
    if r is None:
        return "—"
    if r["error"]:
        return f"Error ({r['error']})"
    return _md(r["final_answer"]) if r["final_answer"] else "No final answer"


def markdown_summary(summary: dict[str, Any]) -> str:
    modes, run = summary["modes"], summary["run"]
    heads = [MODE_HEADINGS[m] for m in modes]
    out = ["# FinMCP Eval · Run summary", ""]
    if summary["pending"]:
        out += [f"**{PENDING_NOTE}** A dash means the mode still has ungraded answers.", ""]

    out += ["| | " + " | ".join(heads) + " |", "| --- |" + " ---: |" * len(heads)]
    out.append("| **Score** | " + " | ".join(f"**{score(m)}**" for m in modes.values()) + " |")
    for label, key in (("Correct", "correct"), ("Incorrect", "incorrect"), ("Partial", "partial"),
                       ("No answer", "no_answer"),
                       ("Not graded yet", "ungraded"), ("Run errors", "errors")):
        out.append(f"| {label} | " + " | ".join(str(m[key]) for m in modes.values()) + " |")
    if "tools" in modes:
        cells = [f"{m['used_tools']} of {m['answered']}" if mode == "tools" else "—" for mode, m in modes.items()]
        out.append("| Called a tool | " + " | ".join(cells) + " |")

    p = summary["paired"]
    if p:
        out += [
            "",
            "## Paired results",
            "",
            f"{p['n']} questions graded in both modes.",
            "",
            "| | Tools correct | Tools not correct |",
            "| --- | ---: | ---: |",
            f"| Baseline correct | {p['both']} | {p['baseline_only']} |",
            f"| Baseline not correct | {p['tools_only']} | {p['neither']} |",
            "",
            _paired_sentence(p),
        ]

    out += ["", "## Question by question", "", f"> {BLIND_NOTE}", ""]
    cols = ["Question", "Gold answer"]
    for mode in modes:
        cols += [f"{MODE_LABELS[mode]}: answer", f"{MODE_LABELS[mode]}: grade"]
    out += ["| " + " | ".join(cols) + " |", "|" + " --- |" * len(cols)]
    for qid, by_mode in summary["questions"].items():
        any_row = next(iter(by_mode.values()))
        gold = any_row["correct_answer"] + (f" ({any_row['answer_unit']})" if any_row["answer_unit"] else "")
        cells = [_md(qid), _md(gold)]
        for mode in modes:
            r = by_mode.get(mode)
            cells += [_answer_cell(r), GRADE_LABELS[r["manual_grade"].strip().lower()] if r else "—"]
        out.append("| " + " | ".join(cells) + " |")

    out += ["", "## Run details", "", "| | |", "| --- | --- |"]
    details = [
        ("Run ID", run["run_id"]),
        ("Backend", run["backend"]),
        ("Model", run["model"]),
        ("Model version", run["model_version"]),
        ("Settings", f"`{run['settings']}`" if run["settings"] else ""),
        ("Run date", run["run_date"]),
        ("Results file", f"`{summary['results']}`"),
    ]
    if "tools" in modes and modes["tools"]["answered"]:
        details.append(("Tool use", _tool_use_sentence(modes["tools"])))
    if summary["coverage"]:
        details.append(("XBRL coverage", summary["coverage"]))
    for label, value in details:
        out.append(f"| {label} | {value if str(value).startswith('`') else _md(value, 200)} |")
    return "\n".join(out) + "\n"


def coverage_line(path: Path) -> str:
    cov = _read_csv(path, ("question_id", "all_found"))
    ids = {r["question_id"] for r in cov}
    full = {r["question_id"] for r in cov if r["all_found"] == "true"}
    return f"XBRL coverage: the tool found every needed figure for {len(full)} of {len(ids)} questions."


def _write_csv(path: Path, columns: tuple[str, ...], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def _read_csv(path: Path, required: tuple[str, ...]) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in required if c not in (reader.fieldnames or ())]
        if missing:
            raise GradingError(f"{path} is missing columns: {', '.join(missing)}")
        return [{k: (v or "") for k, v in r.items() if k is not None} for r in reader]
