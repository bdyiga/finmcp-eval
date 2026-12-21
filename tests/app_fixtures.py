"""Synthetic results rows for the app tests. "Test Corp" and every value here exist only for tests."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from finmcp_eval.evaluate import RESULT_COLUMNS
from finmcp_eval.questions import TEMPLATE_COLUMNS

QUESTION_HEADER = ",".join(TEMPLATE_COLUMNS)


def question_line(qid: str, question: str, qtype: str = "lookup", fy: str = "2023", answer: str = "TEST-GOLD") -> str:
    return f"{qid},{question},{answer},USD,TEST,,revenue,{fy},10-K,{qtype},,Test Corp,"


def questions_csv(n: int = 2) -> str:
    lines = [question_line(f"t{i}", f"Synthetic test question {i}?", "lookup" if i % 2 else "calculation")
             for i in range(1, n + 1)]
    return QUESTION_HEADER + "\n" + "\n".join(lines) + "\n"


SELECTED_FACT: dict[str, Any] = {
    "status": "ok",
    "ticker": "TEST",
    "company_name": "Test Corp",
    "cik": 1234567,
    "metric": "capital_expenditures",
    "fiscal_year": 2023,
    "value": -1577000000,
    "unit": "USD",
    "period_type": "duration",
    "taxonomy": "us-gaap",
    "tag": "PaymentsToAcquirePropertyPlantAndEquipment",
    "period_start": "2023-01-01",
    "period_end": "2023-12-31",
    "fiscal_period": "FY",
    "form": "10-K",
    "filed": "2024-02-15",
    "accession_number": "0001234567-24-000010",
    "filing_index_url": "https://www.sec.gov/Archives/edgar/data/1234567/000123456724000010/",
    "source_url": "https://data.sec.gov/api/xbrl/companyfacts/CIK0001234567.json",
    "selection": {"method": "fiscal_year_label", "explanation": "Synthetic explanation.", "confidence": "high"},
    "restatement_note": None,
    "alternatives": [],
}


def result_row(qid: str, mode: str, **over: Any) -> dict[str, Any]:
    tools = mode == "tools"
    row = {c: "" for c in RESULT_COLUMNS}
    row.update(
        run_id="R-TEST",
        run_date="2026-12-21T12:00:00+00:00",
        question_id=qid,
        question_type="lookup",
        question=f"Synthetic test question {qid}?",
        correct_answer="TEST-GOLD",
        answer_unit="USD",
        mode=mode,
        backend="scripted",
        model="test-model",
        settings="{}",
        answer=f"Synthetic {mode} reasoning.\nFINAL ANSWER: {qid}-{mode}-answer",
        final_answer=f"{qid}-{mode}-answer",
        used_tools="true" if tools else "false",
        num_tool_calls="1" if tools else "0",
        tool_calls=json.dumps([{"name": "get_financial_fact", "args": {"ticker": "TEST"}, "ok": True}]) if tools else "",
        tool_results=json.dumps([SELECTED_FACT]) if tools else "",
        latency_seconds="1.00",
    )
    row.update(over)
    return row


def write_results(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=RESULT_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    return path


def two_question_run(path: Path) -> Path:
    return write_results(path, [result_row(q, m) for q in ("t1", "t2") for m in ("baseline", "tools")])
