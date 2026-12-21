"""Before the run: draft the question list from FinanceBench, then check XBRL coverage.

`draft-questions` applies the mechanical part of the selection rule in README ("Selecting the
30 questions") to the public FinanceBench files you downloaded. It never fetches anything.

`coverage` asks the SEC tool for every figure each question needs, using the metadata columns
(ticker or cik, metric, fiscal_year). No model is involved. Run it only after the 30 questions
are chosen and committed, and report the result as its own number.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from typing import Any

from . import config
from .display import AMBIGUOUS_LINES, STATUS_MARKER, Style, field, format_number, table, unit_label
from .facts import select_fact
from .questions import TEMPLATE_COLUMNS, Question
from .schemas import METRICS
from .sec import SecClient, SecError

MAX_JSONL_BYTES = 50 * 1024 * 1024
FINANCEBENCH_DOC_TYPE = "10K"
FINANCEBENCH_QUESTION_TYPE = "metrics-generated"
COVERAGE_COLUMNS = (
    "question_id",
    "ticker",
    "cik",
    "metric",
    "fiscal_year",
    "status",
    "value",
    "unit",
    "tag",
    "period_start",
    "period_end",
    "form",
    "accession_number",
    "note",
    "all_found",
)


class PrepareError(ValueError):
    pass


# ---------------------------------------------------------------------------
# draft-questions
# ---------------------------------------------------------------------------


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if path.stat().st_size > MAX_JSONL_BYTES:
        raise PrepareError(f"{path} is larger than expected; is it the right file?")
    rows = []
    with path.open(encoding="utf-8") as fh:
        for n, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                raise PrepareError(f"{path} line {n} is not valid JSON") from None
            if not isinstance(obj, dict):
                raise PrepareError(f"{path} line {n} is not a JSON object")
            rows.append(obj)
    return rows


def _text(obj: dict[str, Any], key: str, limit: int = 4000) -> str:
    value = obj.get(key)
    return "" if value is None else str(value).strip()[:limit]


def draft_questions(questions_jsonl: Path, docs_jsonl: Path, out: Path, limit: int = 40) -> int:
    """Write candidate rows, in FinanceBench file order, that are 10-K and metrics-generated."""
    if out.exists():
        raise PrepareError(f"{out} already exists; choose another --out")
    docs = {_text(d, "doc_name"): d for d in _read_jsonl(docs_jsonl)}
    picked, skipped_no_doc = [], 0
    for q in _read_jsonl(questions_jsonl):
        doc = docs.get(_text(q, "doc_name"))
        if doc is None:
            skipped_no_doc += 1
            continue
        if _text(doc, "doc_type") != FINANCEBENCH_DOC_TYPE or _text(q, "question_type") != FINANCEBENCH_QUESTION_TYPE:
            continue
        picked.append((q, doc))
        if len(picked) >= limit:
            break

    width = len(str(max(limit, 1)))
    rows = []
    for n, (q, doc) in enumerate(picked, start=1):
        reasoning = _text(q, "question_reasoning", 200)
        rows.append(
            {
                "question_id": f"q{n:0{max(width, 2)}d}",
                "question": _text(q, "question", 2000),
                "correct_answer": _text(q, "answer", 500),
                "answer_unit": "",
                "ticker": "",
                "cik": "",
                "metric": "",
                "fiscal_year": _text(doc, "doc_period", 10),
                "doc_type": "10-K",
                "question_type": "",
                "financebench_id": _text(q, "financebench_id", 100),
                "company_name": _text(q, "company", 200),
                "notes": f"{_text(q, 'doc_name', 200)}; FinanceBench reasoning: {reasoning}",
            }
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=TEMPLATE_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    print(
        f"wrote {len(rows)} candidates to {out}"
        + (f" ({skipped_no_doc} questions had no matching document row)" if skipped_no_doc else "")
        + "\nNext: fill in ticker, metric, question_type and answer_unit; check fiscal_year; drop any "
        "row the rule excludes and note why in the README; keep the first 30; save as data/questions.csv."
    )
    return 0


# ---------------------------------------------------------------------------
# coverage
# ---------------------------------------------------------------------------


def coverage(questions: list[Question], out: Path, client: SecClient | None = None) -> int:
    if client is None:
        client = SecClient(config.sec_user_agent(), config.cache_dir(), cache_ttl_days=config.cache_ttl_days())
    rows: list[dict[str, Any]] = []
    full = 0
    for q in questions:
        q_rows = [_coverage_row(client, q, m, y) for m in q.metrics for y in q.fiscal_years]
        found = bool(q_rows) and all(r["status"] == "ok" for r in q_rows)
        full += found
        for r in q_rows:
            r["all_found"] = str(found).lower()
        rows.extend(q_rows)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COVERAGE_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    print(coverage_report(rows, len(questions), full, out, Style.for_stream(sys.stdout)))
    return 0


def coverage_report(rows: list[dict[str, Any]], n_questions: int, full: int, out: Path, style: Style) -> str:
    lines = [style.title("FinMCP Eval · XBRL coverage"), ""]
    lines.append(
        table(
            style,
            ("Question", "Metric", "Fiscal year", "Status", "Value", "Unit", "Period end"),
            [
                (r["question_id"], r["metric"], r["fiscal_year"], STATUS_MARKER.get(r["status"], "ERROR"),
                 format_number(r.get("value")), unit_label(r.get("unit")), r.get("period_end"))
                for r in rows
            ],
            right=(4,),
            marker_col=3,
        )
    )
    ambiguous = [r for r in rows if r["status"] == "ambiguous"]
    if ambiguous:
        ids = ", ".join(sorted({f"{r['question_id']} ({r['metric']} {r['fiscal_year']})" for r in ambiguous}))
        lines += ["", f"{style.title('Ambiguous fact')}  {style.marker('AMBIGUOUS')}", *AMBIGUOUS_LINES]
        lines.append(field(style, "Affected", ids))
    failed = sum(r["status"] == "error" for r in rows)
    lines.append("")
    if failed:
        lines.append(
            f"{style.marker('WARNING')}  {failed} of {len(rows)} lookups failed with an error (for example, SEC could "
            "not be reached), so the coverage number below is not final. Fix the cause and run coverage again."
        )
    lines.append(field(style, "Covered", f"The tool found every needed figure for {full} of {n_questions} questions."))
    lines.append(field(style, "Details", out))
    lines.append(
        field(style, "Note", "This checks that the figures exist in XBRL; it does not check them against the gold answers.")
    )
    return "\n".join(lines)


def _coverage_row(client: SecClient, q: Question, metric: str, year: int) -> dict[str, Any]:
    base = {"question_id": q.question_id, "ticker": q.ticker, "cik": q.cik or "", "metric": metric, "fiscal_year": year}
    if metric not in METRICS:
        return {**base, "status": "unsupported_metric", "note": "not in the tool's metric list"}
    try:
        cik = q.cik if q.cik is not None else client.lookup_cik(q.ticker)[0]
        result = select_fact(client.company_facts(cik), metric, year, ticker=q.ticker)
    except SecError as exc:
        return {**base, "status": "error", "note": str(exc)[:300]}
    return {
        **base,
        "cik": cik,
        "status": result["status"],
        "value": result.get("value", ""),
        "unit": result.get("unit", ""),
        "tag": result.get("tag", ""),
        "period_start": result.get("period_start") or "",
        "period_end": result.get("period_end") or "",
        "form": result.get("form") or "",
        "accession_number": result.get("accession_number") or "",
        "note": (result.get("selection") or {}).get("explanation", result.get("message", ""))[:500],
    }
