"""Blind manual grading and the summary. See GRADING.md for the rubric.

1. `export-grading` writes a shuffled sheet with no mode or tool columns, plus a separate key file.
2. You fill in `manual_grade` (correct / incorrect / no_answer) in the sheet, without opening the key.
3. `merge-grades` copies the grades back into the results CSV using the key.
4. `summarize` counts grades per mode and prints the paired table.
"""

from __future__ import annotations

import csv
import math
import random
from collections import Counter
from pathlib import Path

from .evaluate import read_results, write_results_atomic

GRADES = ("correct", "incorrect", "no_answer")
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


def mcnemar_exact_p(b: int, c: int) -> float:
    """Two-sided exact McNemar test: a binomial test on the discordant pairs."""
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(b, c) + 1)) / 2**n
    return min(1.0, 2 * tail)


def summarize(results: Path, coverage: Path | None = None) -> int:
    rows = read_results(results)
    bad = [r for r in rows if r["manual_grade"].strip() and r["manual_grade"].strip().lower() not in GRADES]
    if bad:
        raise GradingError(f"{len(bad)} rows have a manual_grade that is not one of {GRADES}")
    dupes = [k for k, n in Counter((r["question_id"], r["mode"]) for r in rows).items() if n > 1]
    if dupes:
        raise GradingError(f"{results} has more than one row for {dupes[:3]}")

    grade = {(r["question_id"], r["mode"]): r["manual_grade"].strip().lower() for r in rows}
    labels = {"baseline": "Model alone (baseline)", "tools": "Model with MCP tools"}
    print("| Setup | Correct | Incorrect | No answer | Graded | Ungraded |")
    print("| --- | ---: | ---: | ---: | ---: | ---: |")
    for mode in ("baseline", "tools"):
        gs = [g for (q, m), g in grade.items() if m == mode]
        if not gs:
            continue
        c = Counter(gs)
        graded = sum(c[g] for g in GRADES)
        print(
            f"| {labels[mode]} | {c['correct']} / {graded} | {c['incorrect']} | {c['no_answer']} | "
            f"{graded} | {c['']} |"
        )
    print("\nUngraded rows are left out of every count above.")

    both = sorted(q for (q, m), g in grade.items() if m == "baseline" and g and grade.get((q, "tools")))
    if both:
        cell = Counter((grade[(q, "baseline")] == "correct", grade[(q, "tools")] == "correct") for q in both)
        b, c = cell[(True, False)], cell[(False, True)]
        print(f"\nPaired table ({len(both)} questions graded in both modes):\n")
        print("| | Tools correct | Tools not correct |")
        print("| --- | ---: | ---: |")
        print(f"| Baseline correct | {cell[(True, True)]} | {b} |")
        print(f"| Baseline not correct | {c} | {cell[(False, False)]} |")
        print(
            f"\nThe off-diagonal cells are what matter: tools fixed {c} and broke {b}. "
            f"Exact McNemar p = {mcnemar_exact_p(b, c):.3f} (a note, not the headline; with 30 questions "
            "a difference of 2 or 3 is likely noise)."
        )

    tool_rows = [r for r in rows if r["mode"] == "tools" and not r["error"]]
    if tool_rows:
        used = sum(r["used_tools"] == "true" for r in tool_rows)
        calls = sum(int(r["num_tool_calls"] or 0) for r in tool_rows)
        print(f"\nTool use: tools mode called a tool on {used} of {len(tool_rows)} questions ({calls} calls in all).")
    errors = sum(bool(r["error"]) for r in rows)
    if errors:
        print(f"Rows with a run error: {errors} (rerun `finmcp-eval run` with the same --out to retry them).")
    if coverage:
        print(coverage_line(coverage))
    return 0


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
