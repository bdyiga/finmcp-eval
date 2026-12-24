"""Plain-text presentation for the terminal.

Every view here reads fully without color: section titles are in capitals, status is a word
(OK, AMBIGUOUS, MISSING, ERROR) and numbers are right-aligned. Color is a light extra, used only
when writing to a terminal and when the NO_COLOR environment variable is not set
(https://no-color.org). FORCE_COLOR turns it on for a stream that is not a terminal.

Palette (foreground only; the terminal keeps its own background and text color, so labels and
values keep the terminal's own contrast):
    teal   #477A78  section titles, OK
    brass  #B18A50  AMBIGUOUS, the small "·" in titles
    slate  #65717A  short secondary notes
    rust   #A65343  WARNING, MISSING, ERROR
Ivory #F5F1E8 and ink navy #17232D are the page and text colors of the design; the terminal
does not set them.
"""

from __future__ import annotations

import os
import shutil
import textwrap
from dataclasses import dataclass
from typing import Any, Iterable, Sequence, TextIO

from .schemas import METRICS

PALETTE = {
    "ivory": "#F5F1E8",
    "ink": "#17232D",
    "teal": "#477A78",
    "brass": "#B18A50",
    "slate": "#65717A",
    "rust": "#A65343",
}
# 16-color stand-ins for terminals without 24-bit color.
_BASIC = {"teal": "36", "brass": "33", "slate": "90", "rust": "31"}

MARKERS = ("OK", "AMBIGUOUS", "MISSING", "ERROR", "WARNING")
_MARKER_COLOR = {"OK": "teal", "AMBIGUOUS": "brass", "MISSING": "rust", "ERROR": "rust", "WARNING": "rust"}
# Fact tool status -> marker.
STATUS_MARKER = {
    "ok": "OK",
    "ambiguous": "AMBIGUOUS",
    "not_found": "MISSING",
    "unsupported_metric": "MISSING",
    "error": "ERROR",
}
LABEL_WIDTH = 14
DASH = "—"


def color_enabled(stream: TextIO | None) -> bool:
    """Color only for a real terminal, never when NO_COLOR is set, always when FORCE_COLOR is set."""
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    if os.environ.get("TERM") == "dumb" or stream is None:
        return False
    isatty = getattr(stream, "isatty", None)
    try:
        return bool(isatty and isatty())
    except ValueError:  # A closed stream.
        return False


@dataclass(frozen=True)
class Style:
    color: bool = False
    truecolor: bool = False

    @classmethod
    def for_stream(cls, stream: TextIO | None) -> "Style":
        on = color_enabled(stream)
        return cls(color=on, truecolor=on and os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit"))

    def paint(self, text: str, name: str, *, bold: bool = False) -> str:
        if not self.color or not text:
            return text
        if self.truecolor:
            h = PALETTE[name].lstrip("#")
            code = f"38;2;{int(h[0:2], 16)};{int(h[2:4], 16)};{int(h[4:6], 16)}"
        else:
            code = _BASIC[name]
        return f"\033[{'1;' if bold else ''}{code}m{text}\033[0m"

    def title(self, text: str, color: str = "teal") -> str:
        """A section title in capitals. A " · " separator is drawn in brass."""
        text = text.upper()
        if not self.color:
            return text
        parts = text.split(" · ")
        dot = self.paint(" · ", "brass")
        return dot.join(self.paint(p, color, bold=True) for p in parts)

    def label(self, text: str) -> str:
        """Labels stay in the terminal's own text color, which keeps contrast high on light and dark themes."""
        return text

    def note(self, text: str) -> str:
        """Secondary text, such as how many answers are still ungraded."""
        return self.paint(text, "slate")

    def marker(self, marker: str) -> str:
        return self.paint(marker, _MARKER_COLOR.get(marker, "slate"), bold=True)


def width() -> int:
    return max(60, min(shutil.get_terminal_size((88, 24)).columns, 100))


def field(style: Style, label: str, value: Any, *, wrap: int | None = None) -> str:
    """One `Label        value` line; long values wrap under the value column."""
    text = DASH if value is None or value == "" else str(value)
    pad = " " * LABEL_WIDTH
    lines = textwrap.wrap(text, (wrap or width()) - LABEL_WIDTH, break_on_hyphens=False) or [text]
    head = style.label(label.ljust(LABEL_WIDTH)) + lines[0]
    return "\n".join([head, *(pad + ln for ln in lines[1:])])


def table(
    style: Style,
    headers: Sequence[str],
    rows: Iterable[Sequence[Any]],
    *,
    right: Iterable[int] = (),
    marker_col: int | None = None,
) -> str:
    """Aligned columns separated by two spaces. Pads before painting so color never shifts columns."""
    right = set(right)
    body = [[DASH if c is None or c == "" else str(c) for c in r] for r in rows]
    widths = [max(len(h), *(len(r[i]) for r in body)) if body else len(h) for i, h in enumerate(headers)]

    def line(cells: Sequence[str], head: bool = False) -> str:
        out = []
        for i, c in enumerate(cells):
            padded = c.rjust(widths[i]) if i in right else c.ljust(widths[i])
            if head:
                padded = style.label(padded)
            elif i == marker_col and c in MARKERS:
                padded = style.marker(c) + padded[len(c):] if i not in right else padded[: -len(c)] + style.marker(c)
            out.append(padded)
        return "  ".join(out).rstrip()

    return "\n".join([line(headers, head=True), *(line(r) for r in body)])


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------


def format_number(value: Any) -> str:
    """Thousands separators; integers stay whole; other numbers keep their own decimals."""
    if value is None or value == "":
        return DASH
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        if value.is_integer():
            return f"{int(value):,}"
        text = repr(value)
        whole, _, frac = text.partition(".")
        return f"{int(whole):,}.{frac}" if "e" not in text and whole.lstrip("-").isdigit() else text
    text = str(value)
    try:
        return format_number(int(text))
    except ValueError:
        try:
            return format_number(float(text))
        except ValueError:
            return text


def unit_label(unit: str | None) -> str:
    if not unit:
        return ""
    return "USD per share" if unit == "USD/shares" else unit


def metric_label(metric: str) -> str:
    spec = METRICS.get(metric)
    return f"{spec.description} ({metric})" if spec else metric


# ---------------------------------------------------------------------------
# One fact from get_financial_fact
# ---------------------------------------------------------------------------

AMBIGUOUS_LINES = (
    "More than one annual fact matched this metric and period.",
    "Review the listed filing periods before grading this answer.",
)


def _company(result: dict[str, Any]) -> str:
    parts = [result.get("company_name") or "", result.get("ticker") or ""]
    if result.get("cik"):
        parts.append(f"CIK {result['cik']}")
    return " · ".join(p for p in parts if p)


def _period(f: dict[str, Any]) -> str:
    if f.get("period_start"):
        return f"{f['period_start']} to {f['period_end']}"
    return f"Balance at {f['period_end']}" if f.get("period_end") else DASH


def _source(f: dict[str, Any]) -> str:
    form, accn, filed = f.get("form"), f.get("accession_number"), f.get("filed")
    if not (form or accn):
        return DASH
    text = f"SEC filing {form or ''}".rstrip()
    if accn:
        text += f" / {accn}"
    if filed:
        text += f", filed {filed}"
    return text


def fact_block(result: dict[str, Any], style: Style | None = None) -> str:
    """Render one get_financial_fact result: question first, then where the figure came from."""
    s = style or Style()
    status = result.get("status", "error")
    marker = STATUS_MARKER.get(status, "ERROR")
    title = {"OK": "Reported fact", "AMBIGUOUS": "Ambiguous fact", "MISSING": "Missing fact"}.get(marker, "Error")
    # The title names the state (REPORTED FACT, AMBIGUOUS FACT, MISSING FACT or ERROR), so it reads without color.
    # Its color follows the marker: teal for a reported fact, brass when ambiguous, rust when missing.
    out = [s.title(title, _MARKER_COLOR[marker]) if marker != "ERROR" else s.marker("ERROR")]

    if marker == "AMBIGUOUS":
        out += [*AMBIGUOUS_LINES, ""]
    elif marker == "MISSING":
        out += ["No 10-K fact matched this metric and fiscal year.", ""]
    elif marker == "ERROR":
        out += [result.get("message") or "The lookup failed.", ""]

    out.append(field(s, "Metric", metric_label(result.get("metric", ""))))
    out.append(field(s, "Company", _company(result)))
    out.append(field(s, "Fiscal year", result.get("fiscal_year")))
    selection = result.get("selection") or {}

    if marker == "OK":
        out.append(field(s, "Period", _period(result)))
        out.append(field(s, "Value", f"{format_number(result.get('value'))} {unit_label(result.get('unit'))}".strip()))
        out.append(field(s, "Source", _source(result)))
        explanation = selection.get("explanation") or ""
        if result.get("restatement_note"):
            explanation = " ".join(explanation.replace(result["restatement_note"], "").split())
        out.append(field(s, "Selection", explanation))
        out.append(field(s, "Confidence", selection.get("confidence")))
        out.append(field(s, "XBRL tag", f"{result.get('taxonomy', 'us-gaap')}:{result.get('tag')}"))
        if result.get("restatement_note"):
            out.append(field(s, "Restated", result["restatement_note"]))
        for alt in result.get("alternatives") or []:
            vals = ", ".join(format_number(v) for v in alt.get("values", []))
            out.append(field(s, "Alternative", f"{alt.get('tag')}: {vals}"))
        out.append(field(s, "Filing index", result.get("filing_index_url")))
        out.append(_data_line(s, result))
    elif marker == "AMBIGUOUS":
        out.append(field(s, "XBRL tag", f"{result.get('taxonomy', 'us-gaap')}:{result.get('tag')}"))
        out.append(field(s, "Selection", selection.get("explanation")))
        out.append(_data_line(s, result))
        cands = result.get("candidates") or []
        if cands:
            out += ["", s.title("Candidates")]
            out.append(
                table(
                    s,
                    ("Period", "Value", "Unit", "Form", "Filed", "Accession"),
                    [
                        (_period(c), format_number(c.get("value")), unit_label(result.get("unit")), c.get("form"),
                         c.get("filed"), c.get("accession_number"))
                        for c in cands
                    ],
                    right=(1,),
                )
            )
    elif marker == "MISSING":
        spec = METRICS.get(result.get("metric", ""))
        if spec:
            out.append(field(s, "Tags tried", ", ".join(spec.tags)))
        years = result.get("available_fiscal_years")
        out.append(field(s, "Years found", ", ".join(map(str, years)) if years else "none"))
        out.append(_data_line(s, result))
    return "\n".join(line for line in out if line is not None)


def _data_line(s: Style, result: dict[str, Any]) -> str | None:
    if not result.get("source_url"):
        return None
    fetched = result.get("data_fetched_at")
    return field(s, "Data", result["source_url"] + (f" (fetched {fetched})" if fetched else ""))
