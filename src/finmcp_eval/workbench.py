"""Everything the local app needs that is not drawing: questions, runs, evidence and grades.

Kept free of Streamlit so it can be tested directly. The app (app.py) only displays what
these functions return and calls them when a control is used.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import random
import re
import secrets
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from . import config
from .backends import ChatBackend, QuotaExhausted
from .evaluate import (
    MODES,
    ResultsFileError,
    RunStopped,
    answer_status,
    make_backend,
    read_results,
    run_eval,
    write_results_atomic,
)
from .grading import GRADES, GradingError, build_summary, save_grade
from .questions import Question, parse_question_frame

MAX_UPLOAD_BYTES = 1_000_000  # A 30-question CSV is a few kilobytes.
MODE_NAMES = {"baseline": "Model alone", "tools": "With MCP tools"}
GRADE_CHOICES = ("", *GRADES)  # "" is "Not graded".
GRADE_NAMES = {"": "Not graded", "correct": "Correct", "incorrect": "Incorrect", "partial": "Partial",
               "no_answer": "No answer"}
_RESULT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,120}\.csv$")


# ---------------------------------------------------------------------------
# Questions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class QuestionSet:
    """A validated (or rejected) question CSV, held in memory."""

    source: str  # What the reviewer picked, for display only. Never used as a path.
    questions: tuple[Question, ...]
    warnings: tuple[str, ...]
    errors: tuple[str, ...]
    sha256: str
    raw: bytes = field(repr=False, default=b"")

    @property
    def usable(self) -> bool:
        return not self.errors and bool(self.questions)


def parse_question_csv(data: bytes, source: str = "upload") -> QuestionSet:
    """Validate CSV bytes. Never raises for bad content: problems come back in `errors`."""
    digest = hashlib.sha256(data).hexdigest()

    def rejected(msg: str) -> QuestionSet:
        return QuestionSet(source, (), (), (msg,), digest, b"")

    if len(data) > MAX_UPLOAD_BYTES:
        return rejected(f"the file is larger than {MAX_UPLOAD_BYTES // 1000} KB; a question CSV is a few KB")
    if not data.strip():
        return rejected("the file is empty")
    if b"\x00" in data:
        return rejected("the file is not a text CSV")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return rejected("the file is not UTF-8 text; save it as CSV UTF-8 and try again")
    try:
        df = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False)
    except (pd.errors.ParserError, pd.errors.EmptyDataError, ValueError) as exc:
        return rejected(f"could not read the file as CSV ({type(exc).__name__})")
    if df.empty:
        return QuestionSet(source, (), (), ("the file has a header but no question rows",), digest, b"")
    questions, warnings, errors = parse_question_frame(df)
    return QuestionSet(source, tuple(questions), tuple(warnings), tuple(errors), digest, data if not errors else b"")


def local_question_files() -> list[str]:
    """Question CSVs in the data folder, by name. The template is left out because it has no rows."""
    folder = config.data_dir()
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.glob("*.csv") if p.is_file() and p.name != "questions_template.csv")


def read_local_question_file(name: str) -> QuestionSet:
    """Load a CSV that local_question_files() listed. Any other name is refused."""
    if name not in local_question_files():
        raise FileNotFoundError("that file is not in the data folder")
    path = config.data_dir() / name
    if path.stat().st_size > MAX_UPLOAD_BYTES:
        return QuestionSet(name, (), (), ("the file is too large to be a question CSV",), "", b"")
    return parse_question_csv(path.read_bytes(), source=name)


def save_question_copy(qset: QuestionSet) -> Path:
    """Save a validated upload to the data folder under a new, app-chosen name. Never overwrites."""
    if not qset.usable or not qset.raw:
        raise ValueError("only a valid question CSV can be saved")
    folder = config.data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"questions-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.csv"
    with path.open("xb") as fh:
        fh.write(qset.raw)
    return path


def filter_questions(questions: tuple[Question, ...], search: str = "", qtype: str = "") -> list[Question]:
    words = search.lower().split()
    out = []
    for q in questions:
        if qtype and q.question_type != qtype:
            continue
        hay = " ".join([q.question_id, q.question, q.ticker, q.company_name, " ".join(q.metrics)]).lower()
        if all(w in hay for w in words):
            out.append(q)
    return out


# ---------------------------------------------------------------------------
# Runs on disk
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RunInfo:
    name: str  # File name inside the results folder.
    run_id: str
    backend: str
    model: str
    run_date: str
    questions: int
    rows: int
    graded: int
    errors: int

    @property
    def label(self) -> str:
        date = self.run_date[:16].replace("T", " ") if self.run_date else "no answers yet"
        model = self.model or "model not recorded yet"
        return f"{date} · {model} · {self.questions} questions · {self.name}"


def new_results_path() -> Path:
    folder = config.results_dir()
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"app-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{secrets.token_hex(3)}.csv"


def list_runs() -> list[RunInfo]:
    """Results files in the results folder, newest first. Other CSVs (grading sheets, coverage) are skipped."""
    folder = config.results_dir()
    if not folder.is_dir():
        return []
    found = []
    for path in sorted(folder.glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True):
        if not _RESULT_NAME_RE.fullmatch(path.name):
            continue
        try:
            rows = read_results(path)
        except (ResultsFileError, OSError, UnicodeDecodeError, csv.Error):
            continue
        first = rows[0] if rows else {}
        found.append(
            RunInfo(
                name=path.name,
                run_id=first.get("run_id", ""),
                backend=first.get("backend", ""),
                model=first.get("model", ""),
                run_date=first.get("run_date", ""),
                questions=len({r["question_id"] for r in rows}),
                rows=len(rows),
                graded=sum(bool(r["manual_grade"].strip()) for r in rows),
                errors=sum(bool(r["error"]) for r in rows),
            )
        )
    return found


def run_path(name: str) -> Path:
    """Map a run name chosen in the app back to its file. Only names list_runs() could return are accepted."""
    if not _RESULT_NAME_RE.fullmatch(name):
        raise FileNotFoundError("not a results file name")
    folder = config.results_dir()
    path = (folder / name).resolve()
    if path.parent != folder or not path.is_file():
        raise FileNotFoundError("that run is not in the results folder")
    return path


def load_run(name: str) -> list[dict[str, str]]:
    return read_results(run_path(name))


@dataclass(frozen=True)
class Pair:
    """One question with its answer in each mode (None when that mode has no row yet)."""

    question_id: str
    question: str
    correct_answer: str
    answer_unit: str
    question_type: str
    rows: dict[str, dict[str, str]]


def pair_rows(rows: list[dict[str, str]]) -> list[Pair]:
    pairs: dict[str, Pair] = {}
    for r in rows:
        p = pairs.get(r["question_id"])
        if p is None:
            p = pairs[r["question_id"]] = Pair(
                r["question_id"], r["question"], r["correct_answer"], r["answer_unit"], r["question_type"], {}
            )
        p.rows[r["mode"]] = r
    return list(pairs.values())


def score_cards(rows: list[dict[str, str]], name: str) -> list[dict[str, Any]]:
    """Per mode: the score text and a note. The score stays '— / N' until every answer in the mode is graded."""
    summary = build_summary(rows, Path(name))
    cards = []
    for mode in MODES:
        m = summary["modes"].get(mode)
        if m is None:
            continue
        graded = m["total"] - m["ungraded"]
        if graded == 0:
            note = "Not graded"
        elif m["ungraded"]:
            note = f"{graded} of {m['total']} graded"
        else:
            note = f"All {m['total']} graded"
        cards.append(
            {
                "mode": mode,
                "title": MODE_NAMES[mode],
                "score": f"{m['correct'] if not m['ungraded'] else '—'} / {m['total']}",
                "note": note,
                "graded": graded,
                "counts": {k: m[k] for k in ("correct", "incorrect", "partial", "no_answer", "errors")},
            }
        )
    return cards


def overview_table(pairs: list[Pair]) -> pd.DataFrame:
    """One line per question for the comparison overview. Raw answers are shortened, never changed."""
    records = []
    for p in pairs:
        rec: dict[str, Any] = {"Question": p.question_id, "Type": p.question_type.title()}
        for mode in MODES:
            r = p.rows.get(mode)
            rec[f"{MODE_NAMES[mode]}"] = short_answer(r)
            rec[f"{MODE_NAMES[mode]} grade"] = GRADE_NAMES.get(r["manual_grade"].strip().lower(), "Not graded") if r else ""
        records.append(rec)
    return pd.DataFrame.from_records(records)


# ---------------------------------------------------------------------------
# The review desk: one line per question on the left, the open question on the right
# ---------------------------------------------------------------------------

DESK_FILTERS = ("all", "to_grade", "flags")
DESK_FILTER_NAMES = {"all": "All", "to_grade": "To grade", "flags": "Evidence flags"}
# Status words for one tool call, as in the terminal output and run summary.
FACT_MARKERS = {"selected": "OK", "calculated": "OK", "ambiguous": "AMBIGUOUS", "missing": "MISSING", "error": "ERROR"}
_MARKER_ORDER = ("ERROR", "MISSING", "AMBIGUOUS")  # Worst first.


def grade_mark(row: dict[str, str] | None) -> str:
    """The grade of one answer for a table cell: a grade name, "—" if not graded, "" if not run."""
    if row is None:
        return ""
    grade = row["manual_grade"].strip().lower()
    return GRADE_NAMES[grade] if grade in GRADES else "—"


def fact_status(row: dict[str, str] | None) -> str:
    """One word for what the tools found behind an answer: the worst marker, or "3 OK"."""
    if row is None or row["mode"] != "tools":
        return ""
    if row["error"]:
        return "Run error"
    items, problem = evidence_for(row)
    if problem:
        return "Unreadable"
    if not items:
        return "No calls"
    markers = [FACT_MARKERS[ev.kind] for ev in items]
    for worst in _MARKER_ORDER:
        if worst in markers:
            return worst
    return f"{len(markers)} OK"


def needs_grading(pair: Pair) -> bool:
    return any(not r["manual_grade"].strip() for r in pair.rows.values())


def has_flag(pair: Pair) -> bool:
    """True when an answer errored or a tool call came back ambiguous, missing or failed."""
    return any(r["error"] for r in pair.rows.values()) or fact_status(pair.rows.get("tools")) in (
        "Run error", "Unreadable", *_MARKER_ORDER)


def filter_pairs(pairs: list[Pair], which: str) -> list[Pair]:
    if which == "to_grade":
        return [p for p in pairs if needs_grading(p)]
    if which == "flags":
        return [p for p in pairs if has_flag(p)]
    return list(pairs)


def desk_rows(pairs: list[Pair]) -> list[dict[str, str]]:
    """The question list on the review desk. Question text is shortened for the list only."""
    out = []
    for p in pairs:
        text = " ".join(p.question.split())
        out.append({
            "ID": p.question_id,
            "Model alone": grade_mark(p.rows.get("baseline")),
            "With tools": grade_mark(p.rows.get("tools")),
            "Facts": fact_status(p.rows.get("tools")),
            "Question": text if len(text) <= 70 else text[:69] + "…",
        })
    return out


def next_to_grade(pairs: list[Pair], current: str) -> str | None:
    """The next question after `current` (wrapping round) with an ungraded answer, or None."""
    ids = [p.question_id for p in pairs]
    start = ids.index(current) + 1 if current in ids else 0
    for p in pairs[start:] + pairs[:start]:
        if needs_grading(p) and p.question_id != current:
            return p.question_id
    return None


def active_mode(pair: Pair) -> str | None:
    """The answer the grade keys act on: the first mode, in run order, that is not graded yet."""
    for mode in MODES:
        row = pair.rows.get(mode)
        if row is not None and not row["manual_grade"].strip():
            return mode
    return None


# Quick notes: short reasons a grader often writes. They are kept in grader_notes as plain text,
# joined with "; ", so the CSV and the CLI read them like any other note.
QUICK_NOTES = ("Right value", "Wrong year", "Wrong units", "Rounding")


def split_notes(notes: str) -> tuple[list[str], str]:
    """(quick notes found, the rest of the note as typed)."""
    parts = [p.strip() for p in display_text(notes).split(";") if p.strip()]
    tags = [p for p in parts if p in QUICK_NOTES]
    return tags, "; ".join(p for p in parts if p not in QUICK_NOTES)


def join_notes(tags: list[str], free: str) -> str:
    ordered = [t for t in QUICK_NOTES if t in tags]
    return "; ".join([*ordered, *([free.strip()] if free.strip() else [])])


# ---------------------------------------------------------------------------
# Gap to the reference: a hint for the grader, never a grade
# ---------------------------------------------------------------------------

_NUMBER_RE = re.compile(r"(?<![\w.])([-−]?)\$?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?![\w])")
_SCALES = (
    (re.compile(r"\b(percent|pct)\b|%"), "percent", 1.0),
    (re.compile(r"\b(trillions?|tn)\b"), "amount", 1e12),
    (re.compile(r"\b(billions?|bn)\b"), "amount", 1e9),
    (re.compile(r"\b(millions?|mn|mm)\b"), "amount", 1e6),
    (re.compile(r"\b(thousands?)\b"), "amount", 1e3),
)
_CURRENCIES = re.compile(r"\b(usd|eur|gbp|jpy|cad|chf|cny|aud)\b|[€£¥]")


def _read_figure(text: str) -> tuple[float, str, float, str] | None:
    """(value, kind, scale, currency) when the text holds exactly one number and clear units."""
    text = display_text(text).lower().replace("−", "-")
    numbers = _NUMBER_RE.findall(text)
    if len(numbers) != 1:
        return None
    sign, whole, frac = numbers[0]
    value = float(whole.replace(",", "") + frac) * (-1 if sign else 1)
    found = {(kind, scale) for pattern, kind, scale in _SCALES if pattern.search(text)}
    if len(found) > 1:
        return None  # "million" and "billion" in one answer: not safe to read.
    kind, scale = next(iter(found)) if found else ("plain", 1.0)
    currencies = {m.group(0) for m in _CURRENCIES.finditer(text)}
    if len(currencies) > 1:
        return None
    return value, kind, scale, next(iter(currencies), "")


def _trim(x: float, places: int) -> str:
    return f"{x:,.{places}f}".rstrip("0").rstrip(".")


def reference_gap(final_answer: str, correct_answer: str, answer_unit: str = "") -> str:
    """How far an answer is from the reference, as a short hint, or "" when units can't be read safely.

    It compares only when both sides hold exactly one number and their units agree, or both have none:
    percent with percent, amounts with amounts (thousand, million, billion are converted), and the same
    currency if both name one. It never decides a grade.
    """
    answer = _read_figure(final_answer)
    reference = _read_figure(f"{correct_answer} {answer_unit}")
    if answer is None or reference is None:
        return ""
    a, a_kind, a_scale, a_cur = answer
    r, r_kind, r_scale, r_cur = reference
    if a_kind != r_kind or (a_cur and r_cur and a_cur != r_cur):
        return ""
    if r_kind == "plain" and (a_scale != r_scale):
        return ""
    a, r = a * a_scale, r * r_scale
    if r == 0 or (a < 0) != (r < 0):
        return ""
    if abs(a - r) <= abs(r) * 1e-9:
        return "Matches the reference"
    side = "above" if abs(a) > abs(r) else "below"
    if r_kind == "percent":
        return f"{_trim(abs(a - r), 2)} points {side} the reference"
    pct = abs(a - r) / abs(r) * 100
    return f"{'less than 0.1' if pct < 0.05 else _trim(pct, 1)}% {side} the reference"


def graded_count(rows: list[dict[str, str]]) -> int:
    return sum(bool(r["manual_grade"].strip()) for r in rows)


def evidence_rows(items: list[Evidence]) -> list[dict[str, str]]:
    """One line per tool call for the facts table on the Evidence screen."""
    out = []
    for ev in items:
        r = ev.result
        if ev.kind == "calculated":
            value, filing, source = format_value(r.get("result")), "", str(r.get("expression") or "")
        elif ev.kind == "ambiguous":
            n = len([c for c in r.get("candidates") or [] if isinstance(c, dict)])
            value = f"{n} candidates" if n else ""
            filing = ""
            source = ":".join(str(x) for x in (r.get("taxonomy"), r.get("tag")) if x)
        else:
            value = format_value(r.get("value"))
            filing = " · ".join(str(x) for x in (r.get("form"), r.get("filed")) if x)
            source = ":".join(str(x) for x in (r.get("taxonomy"), r.get("tag")) if x)
        args = ev.args if isinstance(ev.args, dict) else {}
        out.append({
            "Call": str(ev.number),
            "Status": FACT_MARKERS[ev.kind],
            "Tool": ev.tool or "unknown",
            "Metric": str(r.get("metric") or args.get("metric") or ""),
            "Value": value,
            "Filing": filing,
            "Tag or expression": source,
        })
    return out


def short_answer(row: dict[str, str] | None) -> str:
    if row is None:
        return "Not run yet"
    status = answer_status(row)
    if status == "Error":
        return f"Error: {row['error']}"
    if status == "No final answer":
        return "No final answer"
    return display_text(row["final_answer"])


def display_text(value: str) -> str:
    """Undo the spreadsheet-safety quote that results files put before text like '=...'."""
    if len(value) > 1 and value[0] == "'" and value[1] in "=+@-\t\r":
        return value[1:]
    return value


def blind_order(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Every answer, shuffled the same way each time for this run, so grading can hide the mode."""
    order = sorted(rows, key=lambda r: (r["question_id"], r["mode"]))
    seed = rows[0]["run_id"] if rows else ""
    random.Random(seed).shuffle(order)
    return order


# ---------------------------------------------------------------------------
# Evidence: the tool calls behind one answer
# ---------------------------------------------------------------------------

EVIDENCE_KINDS = {
    "selected": "Selected fact",
    "ambiguous": "Ambiguous match",
    "missing": "Missing data",
    "error": "Tool error",
    "calculated": "Calculated",
}


@dataclass(frozen=True)
class Evidence:
    number: int
    tool: str
    args: Any
    kind: str  # A key of EVIDENCE_KINDS.
    result: dict[str, Any]
    message: str = ""

    @property
    def kind_label(self) -> str:
        return EVIDENCE_KINDS[self.kind]


def evidence_for(row: dict[str, str]) -> tuple[list[Evidence], str]:
    """Pair up a row's tool calls and results. Returns (evidence, problem); problem is '' when all is well."""
    if row["mode"] != "tools":
        return [], ""
    try:
        calls = json.loads(row["tool_calls"] or "[]")
        results = json.loads(row["tool_results"] or "[]")
    except json.JSONDecodeError:
        return [], "The tool record in this results file could not be read."
    if not isinstance(calls, list) or not isinstance(results, list):
        return [], "The tool record in this results file has an unexpected shape."
    out = []
    for i, call in enumerate(calls):
        call = call if isinstance(call, dict) else {}
        result = results[i] if i < len(results) and isinstance(results[i], dict) else {}
        name = str(call.get("name", ""))[:64]
        if not call.get("ok") or "error" in result and len(result) == 1:
            kind, message = "error", str(result.get("error") or "The tool call failed.")
        elif name == "get_financial_fact":
            status = result.get("status")
            kind = {"ok": "selected", "ambiguous": "ambiguous", "not_found": "missing"}.get(status, "error")
            message = str(result.get("message") or "")
        elif name == "calculate":
            kind, message = "calculated", ""
        else:
            kind, message = "error", "Unexpected tool."
        out.append(Evidence(i + 1, name, call.get("args"), kind, result, message))
    return out, ""


def fact_fields(result: dict[str, Any]) -> list[tuple[str, str]]:
    """The source details of a selected fact, as (label, value) pairs, exactly as the tool returned them."""
    period = result.get("period_end") or ""
    if result.get("period_start"):
        period = f"{result['period_start']} to {period}"
    fields = [
        ("Company", " · ".join(str(x) for x in (result.get("company_name"), result.get("ticker")) if x)),
        ("Metric", str(result.get("metric") or "")),
        ("Value", format_value(result.get("value"))),
        ("Unit", str(result.get("unit") or "")),
        ("Fiscal year", str(result.get("fiscal_year") or "")),
        ("Fiscal period", str(result.get("fiscal_period") or "")),
        ("Period", period),
        ("Period type", str(result.get("period_type") or "")),
        ("Filing form", str(result.get("form") or "")),
        ("Filed", str(result.get("filed") or "")),
        ("XBRL tag", ":".join(str(x) for x in (result.get("taxonomy"), result.get("tag")) if x)),
        ("Accession number", str(result.get("accession_number") or "")),
        ("CIK", str(result.get("cik") or "")),
    ]
    return [(k, v) for k, v in fields if v]


def source_links(result: dict[str, Any]) -> list[tuple[str, str]]:
    """Links to SEC pages for a fact. Only sec.gov addresses are returned."""
    links = []
    for label, key in (("Filing index on EDGAR", "filing_index_url"), ("Company Facts data", "source_url")):
        url = result.get(key)
        if isinstance(url, str) and re.fullmatch(r"https://(www\.sec\.gov|data\.sec\.gov)/[A-Za-z0-9/._\-]*", url):
            links.append((label, url))
    return links


def format_value(value: Any) -> str:
    """Group digits, keep the sign and the reported scale. 1577000000 stays 1,577,000,000."""
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return f"{value:,.10g}" if abs(value) < 1e15 else str(value)
    return str(value)


# ---------------------------------------------------------------------------
# Grades
# ---------------------------------------------------------------------------


def grade_answer(name: str, row: dict[str, str], grade: str, notes: str, manager: "RunManager") -> None:
    """Save one grade. Refused while a run is writing to the same file."""
    path = run_path(name)
    if manager.is_writing(path):
        raise GradingError("this run is still in progress; grade it once it has finished")
    save_grade(path, row["run_id"], row["question_id"], row["mode"], grade, notes)


# ---------------------------------------------------------------------------
# Running a comparison in the background
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RunStatus:
    state: str = "idle"  # idle, running, finished, stopped, failed
    results_name: str = ""
    mode: str = ""
    number: int = 0
    total: int = 0
    question_id: str = ""
    model: str = ""
    message: str = ""
    stop_requested: bool = False
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def running(self) -> bool:
        return self.state == "running"


def preflight(backend: str) -> list[tuple[str, bool, str]]:
    """Settings a comparison needs, as (name, ok, detail). Values are never shown, only whether they are set."""
    checks = []
    if backend == "gemini":
        try:
            config.gemini_api_key()
            checks.append(("Gemini API key", True, "Set"))
        except config.ConfigError:
            checks.append(("Gemini API key", False, "Set GEMINI_API_KEY in .env"))
    try:
        model = config.gemini_model() if backend == "gemini" else config.ollama_model()
        checks.append(("Model", True, model))
    except config.ConfigError as exc:
        checks.append(("Model", False, str(exc)))
    try:
        config.sec_user_agent()
        checks.append(("SEC contact", True, "Set"))
    except config.ConfigError as exc:
        checks.append(("SEC contact", False, str(exc)))
    try:
        config.generation_settings()
        checks.append(("Generation settings", True, "Same in both modes"))
    except config.ConfigError as exc:
        checks.append(("Generation settings", False, str(exc)))
    if backend == "ollama":
        try:
            config.ollama_host()
            checks.append(("Ollama", True, "Local"))
        except config.ConfigError as exc:
            checks.append(("Ollama", False, str(exc)))
    return checks


def same_questions(rows: list[dict[str, str]], questions: tuple[Question, ...]) -> bool:
    """True when every question in a run is in the loaded set with the same text (needed to resume)."""
    by_id = {q.question_id: q.question for q in questions}
    return bool(rows) and all(by_id.get(r["question_id"]) == r["question"] for r in rows)


class RunManager:
    """Runs one comparison at a time in a background thread, for the whole app process.

    Streamlit reruns the page script on every click and on every browser refresh. Keeping the run
    here, outside the script, means a rerun or a second browser tab can only watch it, never start
    another one.
    """

    def __init__(self, backend_factory: Callable[[str], ChatBackend] = make_backend) -> None:
        self._lock = threading.Lock()
        self._status = RunStatus()
        self._thread: threading.Thread | None = None
        self._writing: Path | None = None
        self._backend_factory = backend_factory
        self.server_params: Any = None  # Tests may replace the MCP server command.

    def status(self) -> RunStatus:
        with self._lock:
            return self._status

    def is_writing(self, path: Path) -> bool:
        with self._lock:
            return self._writing is not None and self._writing == path.resolve()

    def start(self, questions: list[Question], out_path: Path, backend: str) -> bool:
        """Start a comparison. Returns False, and changes nothing, if one is already running."""
        with self._lock:
            if self._status.running:
                return False
            if not out_path.exists():
                # An empty results file right away, so the run is listed (and can be opened) at once.
                write_results_atomic(out_path, [])
            self._writing = out_path.resolve()
            self._status = RunStatus(
                state="running",
                results_name=out_path.name,
                total=len(questions),
                message="Starting",
            )
            self._thread = threading.Thread(
                target=self._work, args=(list(questions), out_path, backend), name="finmcp-run", daemon=True
            )
            self._thread.start()
        return True

    def request_stop(self) -> None:
        with self._lock:
            if self._status.running:
                self._status = replace(self._status, stop_requested=True, message="Stopping after this question")

    def wait(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _progress(self, mode: str, number: int, total: int, question_id: str) -> None:
        with self._lock:
            if self._status.stop_requested:
                raise RunStopped()
            self._status = replace(
                self._status, mode=mode, number=number, total=total, question_id=question_id,
                message=f"{MODE_NAMES[mode]} · question {number} of {total}",
            )

    def _finish(self, state: str, message: str, counts: dict[str, int] | None = None) -> None:
        with self._lock:
            self._status = replace(self._status, state=state, message=message, counts=counts or {})
            self._writing = None

    def _work(self, questions: list[Question], out_path: Path, backend_name: str) -> None:
        try:
            # Built in this thread so the model client belongs to this thread's event loop.
            backend = self._backend_factory(backend_name)
            with self._lock:
                self._status = replace(self._status, model=backend.model)
            counts = asyncio.run(
                run_eval(
                    questions, list(MODES), backend, out_path,
                    server_params=self.server_params, progress=self._progress,
                )
            )
        except RunStopped:
            self._finish("stopped", "Stopped. Every finished answer is saved; resume the run to continue.")
        except QuotaExhausted:
            self._finish(
                "stopped",
                "Stopped: the model service is refusing requests (rate limit or daily quota). "
                "Every finished answer is saved; resume the run later.",
            )
        except (config.ConfigError, ResultsFileError) as exc:
            self._finish("failed", str(exc))
        except Exception as exc:  # MCP start-up, network or other failures. Keep the message short.
            text = str(exc).splitlines()[0][:300] if str(exc) else ""
            self._finish("failed", f"The run stopped with {type(exc).__name__}{': ' + text if text else ''}. "
                                   "Finished answers are saved; resume the run to retry the rest.")
        else:
            errors = counts.get("errors", 0)
            note = f" {errors} answers had errors; resume the run to retry them." if errors else ""
            self._finish("finished", f"Finished: {counts.get('ran', 0)} new answers saved.{note}", counts)


_shared: RunManager | None = None
_shared_lock = threading.Lock()


def shared_manager() -> RunManager:
    """The one RunManager for this app process (every browser tab and rerun sees the same one)."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = RunManager()
        return _shared


def set_shared_manager(manager: RunManager | None) -> None:
    """For tests: replace the process-wide manager."""
    global _shared
    with _shared_lock:
        _shared = manager

