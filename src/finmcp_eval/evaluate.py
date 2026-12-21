"""Command-line entry point.

    finmcp-eval validate --questions data/questions.csv
    finmcp-eval fact --ticker MMM --metric capital_expenditures --fiscal-year 2018  # check one figure
    finmcp-eval run --questions data/questions.csv --out results/run1.csv    # rerun the same line to resume
    finmcp-eval export-grading results/run1.csv                              # blind, shuffled grading sheet
    finmcp-eval merge-grades results/run1.csv                                # put the grades back
    finmcp-eval summarize results/run1.csv --markdown results/run1.summary.md  # scores pending until graded
    finmcp-eval coverage --questions data/questions.csv --out results/coverage.csv
    finmcp-eval draft-questions --questions-jsonl ... --docs-jsonl ... --out data/questions_draft.csv
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import logging
import os
import secrets
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from mcp import Client

from . import config, display
from .agent import MAX_TOOL_ROUNDS, AnswerRecord, McpToolExecutor, answer_question, server_parameters
from .backends import ChatBackend, GeminiBackend, OllamaBackend, QuotaExhausted
from .questions import Question, QuestionFileError, load_questions

log = logging.getLogger("finmcp_eval")

MODES = ("baseline", "tools")
MODE_LABELS = {"baseline": "Baseline", "tools": "With tools"}
RESULT_COLUMNS = (
    "run_id",
    "run_date",
    "question_id",
    "question_type",
    "question",
    "correct_answer",
    "answer_unit",
    "mode",
    "backend",
    "model",
    "model_version",
    "settings",
    "answer",
    "final_answer",
    "used_tools",
    "num_tool_calls",
    "tool_calls",
    "tool_results",
    "error",
    "error_message",
    "latency_seconds",
    "manual_grade",
    "grader_notes",
)
EXIT_QUOTA = 3


class ResultsFileError(ValueError):
    pass


class RunStopped(Exception):
    """Raised by a progress callback to stop a run before the next question. Finished rows stay saved."""


# Called before each question: (mode, question number within the mode, questions in the mode, question_id).
ProgressCallback = Callable[[str, int, int, str], None]


def make_backend(name: str) -> ChatBackend:
    settings = config.generation_settings()
    if name == "gemini":
        return GeminiBackend(
            config.gemini_model(),
            settings,
            api_key=config.gemini_api_key(),
            min_interval=config.gemini_min_interval(),
        )
    return OllamaBackend(config.ollama_model(), settings, host=config.ollama_host())


def settings_text(settings: config.GenerationSettings) -> str:
    """The generation settings, as one JSON string. Must match exactly to resume a run."""
    return json.dumps(
        {
            "temperature": settings.temperature,
            "max_output_tokens": settings.max_output_tokens,
            "seed": settings.seed,
            "max_tool_rounds": MAX_TOOL_ROUNDS,
        },
        sort_keys=True,
    )


# ---------------------------------------------------------------------------
# Results file: read, resume, write
# ---------------------------------------------------------------------------


def read_results(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        if tuple(reader.fieldnames or ()) != RESULT_COLUMNS:
            raise ResultsFileError(
                f"{path} does not have the expected results columns; it may be from an older version "
                "of this project. Use a new --out file."
            )
        return list(reader)


def write_results_atomic(path: Path, rows: list[dict[str, Any]]) -> None:
    """Write the whole results file to a temp file, then replace the original in one step."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        with tmp.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=RESULT_COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def prepare_resume(
    out_path: Path, questions: list[Question], backend: ChatBackend, settings: str
) -> tuple[str, list[dict[str, str]], int]:
    """Return (run_id, rows to keep, number of error rows dropped for retry).

    Rows that finished without an error are kept. Rows with an error are dropped so they run again.
    A file made with another model, backend or settings, or for different question text, is refused.
    """
    if not out_path.exists():
        return _new_run_id(), [], 0
    rows = read_results(out_path)
    by_id = {q.question_id: q for q in questions}
    keep, dropped = [], 0
    for i, r in enumerate(rows, start=2):
        if (r["backend"], r["model"], r["settings"]) != (backend.name, backend.model, settings):
            raise ResultsFileError(
                f"{out_path} row {i} was made with backend={r['backend']} model={r['model']} "
                f"settings={r['settings']}; this run uses backend={backend.name} model={backend.model} "
                f"settings={settings}. Both modes must use the same model and settings: use a new --out file."
            )
        q = by_id.get(r["question_id"])
        if q is not None and q.question != r["question"]:
            raise ResultsFileError(
                f"{out_path} row {i}: the text of question {r['question_id']} has changed since this run "
                "started. Use a new --out file."
            )
        if r["error"]:
            dropped += 1
        else:
            keep.append(r)
    run_ids = {r["run_id"] for r in rows if r["run_id"]}
    if len(run_ids) > 1:
        raise ResultsFileError(f"{out_path} mixes several run_ids: {sorted(run_ids)}")
    return (run_ids.pop() if run_ids else _new_run_id()), keep, dropped


def _new_run_id() -> str:
    return f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{secrets.token_hex(3)}"


# ---------------------------------------------------------------------------
# Running the evaluation
# ---------------------------------------------------------------------------


async def run_eval(
    questions: list[Question],
    modes: list[str],
    backend: ChatBackend,
    out_path: Path,
    *,
    server_params: Any = None,
    progress: ProgressCallback | None = None,
) -> dict[str, int]:
    """Run each pending (question, mode) pair once, appending one row as soon as it finishes.

    Returns counts: done (already finished before this run), ran, errors, retried.
    Raises QuotaExhausted if the model API keeps refusing; finished rows are already saved.
    `progress`, if given, is called before each question; it may raise RunStopped to stop the run.
    """
    settings = settings_text(config.generation_settings())
    run_id, keep, dropped = prepare_resume(out_path, questions, backend, settings)
    done = {(r["question_id"], r["mode"]) for r in keep}
    write_results_atomic(out_path, keep)  # Drops error rows so they are retried below.
    if keep or dropped:
        log.info("resuming %s: %d rows already done, %d error rows will be retried", out_path, len(keep), dropped)

    counts = {"done": len(keep), "ran": 0, "errors": 0, "retried": dropped}
    with out_path.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=RESULT_COLUMNS)

        async def run_mode(mode: str, executor: McpToolExecutor | None) -> None:
            pending = [q for q in questions if (q.question_id, mode) not in done]
            already = len(questions) - len(pending)
            for n, q in enumerate(pending, start=1):
                if progress is not None:
                    progress(mode, already + n, len(questions), q.question_id)
                log.info("%-10s  %*d/%d  %s", MODE_LABELS[mode], len(str(len(pending))), n, len(pending), q.question_id)
                started = time.monotonic()
                # Only the question text reaches the model. Metadata columns never do.
                rec = await answer_question(backend, q.question, executor)
                writer.writerow(_row(run_id, q, mode, backend, settings, rec, time.monotonic() - started))
                fh.flush()
                os.fsync(fh.fileno())
                counts["ran"] += 1
                counts["errors"] += rec.error is not None

        try:
            if "baseline" in modes:
                await run_mode("baseline", None)  # No MCP server is started for baseline.
            if "tools" in modes and any((q.question_id, "tools") not in done for q in questions):
                params = server_params or server_parameters()
                async with Client(params, read_timeout_seconds=180) as client:
                    executor = McpToolExecutor(client)
                    await executor.verify_tools()
                    await run_mode("tools", executor)
        finally:
            if isinstance(backend, OllamaBackend):
                await backend.aclose()
    return counts


def _row(
    run_id: str,
    q: Question,
    mode: str,
    backend: ChatBackend,
    settings: str,
    rec: AnswerRecord,
    latency: float,
) -> dict[str, Any]:
    tools_mode = mode == "tools"
    row = {
        "run_id": run_id,
        "run_date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "question_id": q.question_id,
        "question_type": q.question_type,
        "question": q.question,
        "correct_answer": q.correct_answer,
        "answer_unit": q.answer_unit,
        "mode": mode,
        "backend": backend.name,
        "model": backend.model,
        "model_version": rec.model_version,
        "settings": settings,
        "answer": rec.answer,
        "final_answer": rec.final_answer,
        "used_tools": str(bool(rec.tool_calls)).lower(),
        "num_tool_calls": len(rec.tool_calls),
        "tool_calls": json.dumps([{"name": t.name, "args": t.args, "ok": t.ok} for t in rec.tool_calls], default=str)
        if tools_mode
        else "",
        "tool_results": json.dumps([t.result if t.ok else {"error": t.error} for t in rec.tool_calls], default=str)
        if tools_mode
        else "",
        "error": rec.error or "",
        "error_message": rec.error_message or "",
        "latency_seconds": f"{latency:.2f}",
        "manual_grade": "",
        "grader_notes": "",
    }
    return {k: csv_safe(v) for k, v in row.items()}


def csv_safe(value: Any) -> Any:
    """Stop spreadsheet apps from treating untrusted text (model output) as a formula."""
    if not isinstance(value, str) or not value:
        return value
    if value[0] in "=+@\t\r" or (value[0] == "-" and not value[1:2].replace(".", "").isdigit()):
        return "'" + value
    return value


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    from . import grading, prepare

    parser = argparse.ArgumentParser(
        prog="finmcp-eval", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    val = sub.add_parser("validate", help="check the question CSV and list any problems")
    val.add_argument("--questions", type=Path, required=True)

    fact = sub.add_parser("fact", help="look up one reported figure and show where it came from")
    fact.add_argument("--ticker", required=True, help="stock ticker, e.g. MMM")
    fact.add_argument("--cik", type=int, help="SEC CIK, for a renamed or delisted company; wins over --ticker")
    fact.add_argument("--metric", required=True, help="a supported metric name (see README)")
    fact.add_argument("--fiscal-year", type=int, required=True, help="the company's own fiscal year")
    fact.add_argument("--json", action="store_true", help="print the raw tool result as JSON")

    run = sub.add_parser("run", help="run every question in each mode; rerun the same command to resume")
    run.add_argument("--questions", type=Path, required=True, help="question CSV (see README)")
    run.add_argument("--out", type=Path, required=True, help="results CSV; if it exists, the run resumes")
    run.add_argument("--modes", default=",".join(MODES), help="comma-separated subset of: baseline,tools")
    run.add_argument("--backend", choices=("gemini", "ollama"), default="gemini")
    run.add_argument("--limit", type=int, help="only the first N questions (for a quick trial)")

    exp = sub.add_parser("export-grading", help="write a shuffled grading sheet with no mode or tool columns")
    exp.add_argument("results", type=Path)
    exp.add_argument("--sheet", type=Path, help="default: <results>.grading.csv")
    exp.add_argument("--key", type=Path, help="default: <results>.grading-key.csv (do not open while grading)")

    mrg = sub.add_parser("merge-grades", help="copy grades from the grading sheet into the results CSV")
    mrg.add_argument("results", type=Path)
    mrg.add_argument("--sheet", type=Path)
    mrg.add_argument("--key", type=Path)

    summ = sub.add_parser("summarize", help="tabulate the manual grades")
    summ.add_argument("results", type=Path)
    summ.add_argument("--coverage", type=Path, help="coverage CSV from `finmcp-eval coverage`, to add one line")
    summ.add_argument("--markdown", type=Path, help="also write the summary as Markdown to this file")

    cov = sub.add_parser("coverage", help="check which questions' figures the XBRL tool can find (uses metadata)")
    cov.add_argument("--questions", type=Path, required=True)
    cov.add_argument("--out", type=Path, required=True)

    draft = sub.add_parser("draft-questions", help="apply the selection rule to the FinanceBench files")
    draft.add_argument("--questions-jsonl", type=Path, required=True, help="financebench_open_source.jsonl")
    draft.add_argument("--docs-jsonl", type=Path, required=True, help="financebench_document_information.jsonl")
    draft.add_argument("--out", type=Path, required=True)
    draft.add_argument("--limit", type=int, default=40, help="how many candidates to list, in file order")

    args = parser.parse_args(argv)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(MarkerFormatter(display.Style.for_stream(sys.stderr)))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    # The HTTP libraries log full request URLs at INFO; keep them quiet.
    for noisy in ("httpx", "httpcore", "google_genai", "mcp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    try:
        if args.command == "validate":
            questions, warnings = load_questions(args.questions)
            style = display.Style.for_stream(sys.stdout)
            for w in warnings:
                print(f"{style.marker('WARNING')}  {w}")
            n = len(questions)
            print(f"{style.marker('OK')}  {n} {'question' if n == 1 else 'questions'} in {args.questions}")
            return 0
        if args.command == "fact":
            return fact_command(args)
        if args.command == "export-grading":
            return grading.export_grading(args.results, args.sheet, args.key)
        if args.command == "merge-grades":
            return grading.merge_grades(args.results, args.sheet, args.key)
        if args.command == "summarize":
            return grading.summarize(args.results, args.coverage, markdown=args.markdown)
        if args.command == "coverage":
            questions, _ = load_questions(args.questions)
            return prepare.coverage(questions, args.out)
        if args.command == "draft-questions":
            return prepare.draft_questions(args.questions_jsonl, args.docs_jsonl, args.out, args.limit)
        return _run_command(parser, args)
    except (
        QuestionFileError,
        ResultsFileError,
        grading.GradingError,
        prepare.PrepareError,
        config.ConfigError,
        FileNotFoundError,
    ) as exc:
        print_error(exc)
        return 2


def print_error(exc: BaseException | str) -> None:
    print(f"{display.Style.for_stream(sys.stderr).marker('ERROR')}  {exc}", file=sys.stderr)


class MarkerFormatter(logging.Formatter):
    """Progress lines stay plain; warnings and errors start with a WARNING or ERROR marker."""

    def __init__(self, style: display.Style) -> None:
        super().__init__("%(message)s")
        self.style = style

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        if record.levelno >= logging.ERROR:
            return f"{self.style.marker('ERROR')}  {text}"
        if record.levelno >= logging.WARNING:
            return f"{self.style.marker('WARNING')}  {text}"
        return text


def fact_command(args: argparse.Namespace, client: Any = None) -> int:
    """Look up one figure with the same code the MCP tool uses. Exit 0 = OK, 1 = ambiguous or missing."""
    from pydantic import ValidationError

    from .schemas import FactArgs
    from .sec import SecClient, SecError
    from .server import find_fact

    try:
        fact_args = FactArgs.model_validate(
            {"ticker": args.ticker, "metric": args.metric, "fiscal_year": args.fiscal_year, "cik": args.cik}
        )
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:5])
        print_error(f"invalid arguments: {problems}")
        return 2
    if client is None:
        client = SecClient(config.sec_user_agent(), config.cache_dir(), cache_ttl_days=config.cache_ttl_days())
    try:
        result = find_fact(client, fact_args)
    except SecError as exc:
        result = {
            "status": "error",
            "message": str(exc),
            "ticker": fact_args.ticker,
            "cik": args.cik,
            "metric": args.metric,
            "fiscal_year": args.fiscal_year,
        }
    if args.json:
        print(json.dumps(result, indent=2, default=str))
    else:
        print(display.fact_block(result, display.Style.for_stream(sys.stdout)))
    return {"ok": 0, "ambiguous": 1, "not_found": 1}.get(result["status"], 2)


def _run_command(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    if not modes or any(m not in MODES for m in modes):
        parser.error(f"--modes must be a comma-separated subset of {','.join(MODES)}")
    questions, warnings = load_questions(args.questions)
    for w in warnings:
        log.warning(w)
    if args.limit:
        questions = questions[: args.limit]
    if "tools" in modes:
        config.sec_user_agent()  # Fail early if SEC contact details are missing.
    backend = make_backend(args.backend)
    log.info("backend=%s model=%s questions=%d modes=%s", backend.name, backend.model, len(questions), modes)
    try:
        counts = asyncio.run(run_eval(questions, modes, backend, args.out))
    except QuotaExhausted as exc:
        print_error(
            f"Stopped: {exc}\nThe model API is still refusing requests (rate limit or daily quota). "
            f"Every finished row is saved in {args.out}. Run the same command again later to resume."
        )
        return EXIT_QUOTA
    log.info(
        "wrote %s: %d new rows (%d with errors), %d already done",
        args.out,
        counts["ran"],
        counts["errors"],
        counts["done"],
    )
    if counts["errors"]:
        log.warning("rows with errors are retried when you run the same command again")
    print(run_block(read_results(args.out), args.out, display.Style.for_stream(sys.stdout)))
    return 0


def answer_status(row: dict[str, str]) -> str:
    """Complete, No final answer, or Error. Says nothing about whether the answer is right."""
    if row.get("error"):
        return "Error"
    return "Complete" if row.get("final_answer") else "No final answer"


def run_block(rows: list[dict[str, str]], out: Path, style: display.Style) -> str:
    """What a run produced, per mode. Grades are always pending here: grading happens by hand later."""
    first = rows[0] if rows else {}
    model = " · ".join(p for p in (first.get("backend"), first.get("model"), first.get("model_version")) if p)
    table_rows = []
    for mode in MODES:
        statuses = [answer_status(r) for r in rows if r["mode"] == mode]
        if statuses:
            table_rows.append(
                (MODE_LABELS[mode], statuses.count("Complete"), statuses.count("No final answer"),
                 statuses.count("Error"), len(statuses))
            )
    lines = [
        style.title("FinMCP Eval · Run"),
        "",
        display.field(style, "Run", first.get("run_id")),
        display.field(style, "Model", model),
        display.field(style, "Results", out),
        "",
        display.table(style, ("Mode", "Complete", "No final answer", "Error", "Total"), table_rows,
                      right=(1, 2, 3, 4)),
        "",
        display.field(style, "Grades", f"Pending. Next: finmcp-eval export-grading {out}"),
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
