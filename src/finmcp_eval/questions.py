"""Load and validate the question CSV. See README "Question CSV".

Only the `question` column is ever sent to the model. Every other column is metadata
for validation, coverage checks, grading and analysis.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from .schemas import METRICS, normalize_ticker, validate_cik, validate_fiscal_year

# `ticker` must be present as a column but may be blank in a row that gives a `cik`.
REQUIRED_COLUMNS = (
    "question_id",
    "question",
    "correct_answer",
    "ticker",
    "metric",
    "fiscal_year",
    "doc_type",
    "question_type",
)
OPTIONAL_COLUMNS = ("answer_unit", "cik", "financebench_id", "company_name", "notes")
TEMPLATE_COLUMNS = (
    "question_id",
    "question",
    "correct_answer",
    "answer_unit",
    "ticker",
    "cik",
    "metric",
    "fiscal_year",
    "doc_type",
    "question_type",
    "financebench_id",
    "company_name",
    "notes",
)
QUESTION_TYPES = frozenset({"lookup", "calculation"})
ALLOWED_DOC_TYPE = "10-K"
EXPECTED_QUESTION_COUNT = 30
MAX_QUESTION_CHARS = 2000
_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


class QuestionFileError(ValueError):
    pass


@dataclass(frozen=True)
class Question:
    question_id: str
    question: str
    correct_answer: str
    ticker: str
    metrics: tuple[str, ...]
    fiscal_years: tuple[int, ...]
    doc_type: str
    question_type: str
    answer_unit: str = ""
    cik: int | None = None
    financebench_id: str = ""
    company_name: str = ""
    notes: str = ""


def load_questions(path: Path) -> tuple[list[Question], list[str]]:
    """Return (questions, warnings). Raises QuestionFileError listing every problem, by row number."""
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    questions, warnings, errors = parse_question_frame(df)
    if errors and errors[0].startswith("missing required columns"):
        raise QuestionFileError(f"{path}: {errors[0]}")
    if errors:
        raise QuestionFileError(f"{path}: {len(errors)} problem(s):\n  " + "\n  ".join(errors))
    return questions, warnings


def parse_question_frame(df: pd.DataFrame) -> tuple[list[Question], list[str], list[str]]:
    """Validate a question table. Returns (questions, warnings, errors); errors name the CSV row."""
    df = df.copy()
    df.columns = [str(c).strip() for c in df.columns]
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        return [], [], [
            f"missing required columns: {', '.join(missing)} (see data/questions_template.csv for the full header)"
        ]
    unknown = [c for c in df.columns if c not in REQUIRED_COLUMNS + OPTIONAL_COLUMNS]
    warnings = [f"ignoring unknown columns: {', '.join(unknown)}"] if unknown else []

    errors: list[str] = []
    questions: list[Question] = []
    seen: set[str] = set()
    for i, row in enumerate(df.to_dict("records"), start=2):  # Row 1 is the header.
        row = {k: str(v).strip() for k, v in row.items()}
        where = f"row {i}"
        qid = row["question_id"]
        if qid:
            where += f" ({qid[:64]})"
        if not _ID_RE.fullmatch(qid):
            errors.append(f"{where}: question_id must be 1-64 letters, digits, '_' or '-'")
        elif qid in seen:
            errors.append(f"{where}: duplicate question_id {qid}")
        seen.add(qid)
        if not row["question"]:
            errors.append(f"{where}: question text is empty")
        elif len(row["question"]) > MAX_QUESTION_CHARS:
            errors.append(f"{where}: question is longer than {MAX_QUESTION_CHARS} characters")
        if not row["correct_answer"]:
            errors.append(f"{where}: correct_answer is empty")
        if row["question_type"] not in QUESTION_TYPES:
            errors.append(
                f"{where}: question_type is '{row['question_type'][:30]}', must be one of {sorted(QUESTION_TYPES)}"
            )
        if row["doc_type"] != ALLOWED_DOC_TYPE:
            errors.append(
                f"{where}: doc_type is '{row['doc_type'][:30]}', must be {ALLOWED_DOC_TYPE} "
                "(10-Q, 8-K and earnings-call questions are out of scope)"
            )

        cik: int | None = None
        if row.get("cik"):
            try:
                cik = validate_cik(row["cik"])
            except ValueError as exc:
                errors.append(f"{where}: {exc}")
        ticker = ""
        if row["ticker"]:
            try:
                ticker = normalize_ticker(row["ticker"])
            except ValueError as exc:
                errors.append(f"{where}: {exc}")
        elif cik is None:
            errors.append(f"{where}: give a ticker, or a cik when the ticker no longer exists")

        metrics = tuple(m.strip() for m in row["metric"].split(";") if m.strip())
        if not metrics:
            errors.append(f"{where}: metric is empty")
        for m in metrics:
            if m not in METRICS:
                warnings.append(f"{where}: metric '{m[:40]}' is not supported by get_financial_fact")
        years: list[int] = []
        year_errors = False
        for y in (y.strip() for y in row["fiscal_year"].split(";") if y.strip()):
            try:
                years.append(validate_fiscal_year(int(y)))
            except ValueError as exc:
                year_errors = True
                msg = str(exc) if "between" in str(exc) else "must be a whole year such as 2023"
                errors.append(f"{where}: fiscal_year '{y[:10]}' {msg}")
        if not years and not year_errors:
            errors.append(f"{where}: fiscal_year is empty")
        questions.append(
            Question(
                question_id=qid,
                question=row["question"],
                correct_answer=row["correct_answer"],
                ticker=ticker,
                metrics=metrics,
                fiscal_years=tuple(years),
                doc_type=row["doc_type"],
                question_type=row["question_type"],
                answer_unit=row.get("answer_unit", ""),
                cik=cik,
                financebench_id=row.get("financebench_id", ""),
                company_name=row.get("company_name", ""),
                notes=row.get("notes", ""),
            )
        )
    if errors:
        return [], warnings, errors
    if len(questions) != EXPECTED_QUESTION_COUNT:
        warnings.append(f"expected {EXPECTED_QUESTION_COUNT} questions, found {len(questions)}")
    return questions, warnings, errors
