"""Terminal presentation: plain text first, color only for a terminal, never with NO_COLOR."""

from __future__ import annotations

import argparse
import io
import logging
import re
from pathlib import Path

import pytest

from finmcp_eval import display
from finmcp_eval.display import Style, color_enabled, fact_block, format_number, table
from finmcp_eval.evaluate import MarkerFormatter, fact_command, run_block
from finmcp_eval.facts import select_fact
from finmcp_eval.prepare import coverage_report

from conftest import fact, facts_doc

ANSI = re.compile(r"\x1b\[[0-9;]*m")


class Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("NO_COLOR", "FORCE_COLOR", "COLORTERM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")


# --- When color is used ---------------------------------------------------------------


def test_color_only_for_a_terminal():
    assert color_enabled(Tty()) is True
    assert color_enabled(io.StringIO()) is False
    assert color_enabled(None) is False


def test_no_color_wins_even_on_a_terminal(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert color_enabled(Tty()) is False
    assert Style.for_stream(Tty()).marker("OK") == "OK"


def test_force_color_and_dumb_terminal(monkeypatch):
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert color_enabled(io.StringIO()) is True
    monkeypatch.delenv("FORCE_COLOR")
    monkeypatch.setenv("TERM", "dumb")
    assert color_enabled(Tty()) is False


def test_truecolor_uses_the_palette(monkeypatch):
    monkeypatch.setenv("COLORTERM", "truecolor")
    s = Style.for_stream(Tty())
    assert s.truecolor
    assert "38;2;71;122;120" in s.marker("OK")  # Muted teal #477A78.
    assert "38;2;166;83;67" in s.marker("ERROR")  # Muted rust #A65343.
    assert "38;2;177;138;80" in s.marker("AMBIGUOUS")  # Restrained brass #B18A50.
    basic = Style(color=True)
    assert basic.marker("OK") == "\x1b[1;36mOK\x1b[0m"


def test_titles_are_capitals_and_dot_is_kept():
    assert Style().title("FinMCP Eval · Run summary") == "FINMCP EVAL · RUN SUMMARY"
    colored = Style(color=True).title("FinMCP Eval · Run")
    assert ANSI.sub("", colored) == "FINMCP EVAL · RUN"


# --- Numbers and tables -----------------------------------------------------------------


@pytest.mark.parametrize(
    "value, expected",
    [
        (1577000000, "1,577,000,000"),
        (-2500, "-2,500"),
        (4.0, "4"),
        (2.48, "2.48"),
        ("1200", "1,200"),
        ("12.5", "12.5"),
        (None, "—"),
        ("", "—"),
        ("n/a", "n/a"),
    ],
)
def test_format_number(value, expected):
    assert format_number(value) == expected


def test_table_right_aligns_numbers_and_color_does_not_shift_columns():
    rows = [("q1", "OK", "1,000"), ("q2", "MISSING", ""), ("q10", "ERROR", "12")]
    plain = table(Style(), ("Question", "Status", "Value"), rows, right=(2,), marker_col=1)
    colored = table(Style(color=True), ("Question", "Status", "Value"), rows, right=(2,), marker_col=1)
    assert ANSI.sub("", colored) == plain
    lines = plain.splitlines()
    assert lines[1].endswith("1,000") and lines[3].endswith("   12")
    assert lines[2].split() == ["q2", "MISSING", "—"]
    assert len({len(l) for l in lines}) == 1  # Every line the same width: columns line up.


# --- Facts ----------------------------------------------------------------------------


def doc():
    a23, a24 = "0001234567-24-000010", "0001234567-25-000010"
    return facts_doc(
        {
            "Revenues": {
                "USD": [
                    fact(1000, "2023-12-31", start="2023-01-01", fy=2023, accn=a23, filed="2024-02-15"),
                    fact(1200, "2024-12-31", start="2024-01-01", fy=2024, accn=a24, filed="2025-02-15"),
                    fact(1250, "2024-12-31", start="2024-01-01", fy=2024, form="10-K/A",
                         accn="0001234567-25-000020", filed="2025-05-01"),
                ]
            },
        }
    )


def test_reported_fact_block_puts_the_source_in_view():
    text = fact_block(select_fact(doc(), "revenue", 2023, ticker="TEST"))
    lines = text.splitlines()
    assert lines[0] == "REPORTED FACT"
    labels = [l[: display.LABEL_WIDTH].strip() for l in lines[1:8]]
    assert labels == ["Metric", "Company", "Fiscal year", "Period", "Value", "Source", "Selection"]
    assert "Period        2023-01-01 to 2023-12-31" in text
    assert "Value         1,000 USD" in text
    assert "Source        SEC filing 10-K / 0001234567-24-000010, filed 2024-02-15" in text
    assert "XBRL tag      us-gaap:Revenues" in text
    assert "\x1b[" not in text


def test_ambiguous_fact_block_lists_candidates_and_no_value():
    text = fact_block(select_fact(doc(), "revenue", 2024, ticker="TEST"))
    assert text.splitlines()[:3] == [
        "AMBIGUOUS FACT",
        "More than one annual fact matched this metric and period.",
        "Review the listed filing periods before grading this answer.",
    ]
    assert not any(l.startswith("Value ") for l in text.splitlines())  # No single value is chosen.
    assert "1,200" in text and "1,250" in text and "10-K/A" in text


def test_fact_titles_take_the_marker_color(monkeypatch):
    s = Style(color=True, truecolor=True)
    assert "38;2;71;122;120" in fact_block(select_fact(doc(), "revenue", 2023, ticker="TEST"), s).splitlines()[0]
    assert "38;2;177;138;80" in fact_block(select_fact(doc(), "revenue", 2024, ticker="TEST"), s).splitlines()[0]
    assert "38;2;166;83;67" in fact_block(select_fact(doc(), "inventory", 2023, ticker="TEST"), s).splitlines()[0]


def test_missing_and_error_blocks():
    missing = fact_block(select_fact(doc(), "inventory", 2023, ticker="TEST"))
    assert missing.startswith("MISSING FACT\nNo 10-K fact matched")
    assert "Tags tried    InventoryNet" in missing
    err = fact_block({"status": "error", "message": "SEC could not be reached", "metric": "revenue",
                      "ticker": "TEST", "fiscal_year": 2023})
    assert err.splitlines()[:2] == ["ERROR", "SEC could not be reached"]


def test_balance_sheet_fact_shows_balance_date():
    d = facts_doc({"Assets": {"USD": [fact(5500, "2023-12-31", fy=2023)]}})
    text = fact_block(select_fact(d, "total_assets", 2023, ticker="TEST"))
    assert "Period        Balance at 2023-12-31" in text


def test_fact_command_prints_block_and_exit_codes(make_sec_client, capsys):
    sec, _ = make_sec_client(doc())

    def run(metric, year, json_out=False):
        args = argparse.Namespace(ticker="TEST", cik=None, metric=metric, fiscal_year=year, json=json_out)
        return fact_command(args, client=sec)

    assert run("revenue", 2023) == 0
    out = capsys.readouterr().out
    assert out.startswith("REPORTED FACT") and "\x1b[" not in out
    assert run("revenue", 2024) == 1
    assert capsys.readouterr().out.startswith("AMBIGUOUS FACT")
    assert run("inventory", 2023) == 1
    assert run("revenue", 2023, json_out=True) == 0
    assert '"status": "ok"' in capsys.readouterr().out.split("MISSING FACT")[-1]
    assert run("not_a_metric", 2023) == 2
    assert "ERROR  invalid arguments" in capsys.readouterr().err


# --- Run, coverage and log lines -------------------------------------------------------------


def test_run_block_reports_status_and_pending_grades():
    rows = [
        {"run_id": "R1", "backend": "gemini", "model": "m", "model_version": "", "mode": "baseline",
         "final_answer": "x", "error": ""},
        {"run_id": "R1", "backend": "gemini", "model": "m", "model_version": "", "mode": "baseline",
         "final_answer": "", "error": ""},
        {"run_id": "R1", "backend": "gemini", "model": "m", "model_version": "", "mode": "tools",
         "final_answer": "", "error": "backend_error"},
    ]
    text = run_block(rows, Path("results/run1.csv"), Style())
    lines = text.splitlines()
    assert lines[0] == "FINMCP EVAL · RUN"
    assert any(l.split() == ["Baseline", "1", "1", "0", "2"] for l in lines)
    assert any(l.split() == ["With", "tools", "0", "0", "1", "1"] for l in lines)
    assert "Pending. Next: finmcp-eval export-grading results/run1.csv" in text


def test_coverage_report_markers_and_ambiguous_warning():
    rows = [
        {"question_id": "q1", "metric": "revenue", "fiscal_year": 2023, "status": "ok", "value": 1000,
         "unit": "USD", "period_end": "2023-12-31"},
        {"question_id": "q2", "metric": "revenue", "fiscal_year": 2024, "status": "ambiguous", "value": "",
         "unit": "USD", "period_end": ""},
        {"question_id": "q3", "metric": "inventory", "fiscal_year": 2023, "status": "not_found"},
        {"question_id": "q4", "metric": "revenue", "fiscal_year": 2023, "status": "error"},
    ]
    text = coverage_report(rows, 4, 1, Path("results/coverage.csv"), Style())
    for marker in ("OK", "AMBIGUOUS", "MISSING", "ERROR"):
        assert re.search(rf"\b{marker}\b", text), marker
    assert "AMBIGUOUS FACT" in text and "q2 (revenue 2024)" in text
    assert "WARNING  1 of 4 lookups failed" in text
    assert "every needed figure for 1 of 4 questions" in text
    colored = coverage_report(rows, 4, 1, Path("results/coverage.csv"), Style(color=True))
    assert ANSI.sub("", colored) == text


def test_log_lines_get_text_markers():
    fmt = MarkerFormatter(Style())

    def rec(level, msg):
        return logging.LogRecord("x", level, __file__, 1, msg, None, None)

    assert fmt.format(rec(logging.INFO, "Baseline  1/30  q01")) == "Baseline  1/30  q01"
    assert fmt.format(rec(logging.WARNING, "retry later")) == "WARNING  retry later"
    assert fmt.format(rec(logging.ERROR, "failed")) == "ERROR  failed"
