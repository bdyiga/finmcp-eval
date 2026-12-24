# FinMCP Eval

A small, auditable benchmark for comparing a language model’s financial answers with and without SEC
XBRL tools.

**Trace the figure. Check the answer.**

**[Try the demo](https://bdyiga.github.io/finmcp-eval/)**: click through the review desk on made-up sample data,
with nothing to install.

> **Results: pending.** No benchmark run has been completed and hand-graded yet, so nothing here says
> whether the tools change accuracy. Scores appear only after you run the questions and grade every
> answer yourself.

**The question this project tests:** on 30 FinanceBench 10-K lookup and calculation questions about
standard reported metrics, does giving the model an SEC XBRL lookup and a calculator change how many
it answers correctly? Results apply only to that kind of question.

The benchmark runs only on your own computer. A local browser app (Streamlit, served on `127.0.0.1`) loads the
questions, runs the comparison, shows the SEC source behind each answer and records your grades. The
same steps also work as terminal commands. Everything is saved as a CSV or Markdown file that you can
read, diff and check.

## What is compared

The same Gemini model answers the same questions twice:

| Mode | What the model gets |
| --- | --- |
| `baseline` | The question text only. No tool definitions are sent and no MCP server is started. |
| `tools` | The question text, plus two tools from a local MCP server: `get_financial_fact` (SEC Company Facts XBRL data) and `calculate` (validated arithmetic). |

Everything else is identical in both modes: the model, the system instruction, temperature 0, the
seed and the token limit. Answers are graded by hand, blind to the mode. There is no LLM judge.

## Results

Pending. After the 30 questions are chosen by the rule below, committed, run and hand-graded, replace
this section with the Markdown summary from
`finmcp-eval summarize results/run1.csv --coverage results/coverage.csv --markdown results/run1.summary.md`.

| Setup | Correct |
| --- | ---: |
| Model alone | — / 30 |
| Model with MCP tools | — / 30 |

A dash means the answers are not all graded yet. The summary’s “Run details” table records the model,
model version, settings and run date; add these two lines by hand:

Grader(s): ____ · Questions dropped: none

## Check a figure

`finmcp-eval fact` looks up one reported figure with the same code the MCP tool uses, and shows where it
came from. Values are in SEC’s raw units (dollars, not millions) and keep SEC’s sign.

```bash
uv run --env-file .env finmcp-eval fact --ticker [ticker] --metric revenue --fiscal-year [fiscal year]
```

The layout below uses placeholders; it is not real output.

```text
REPORTED FACT
Metric        Total revenue / net sales (revenue)
Company       [company name] · [ticker] · CIK [cik]
Fiscal year   [fiscal year]
Period        [period start] to [period end]
Value         [reported value] [unit]
Source        SEC filing [form] / [accession], filed [filing date]
Selection     [brief reason this fact matched]
Confidence    [high or medium]
XBRL tag      us-gaap:[tag]
Filing index  [SEC filing index link]
Data          [SEC Company Facts link]
```

Balance-sheet figures show `Period  Balance at [period end]`. When the filings disagree, no value is
chosen:

```text
AMBIGUOUS FACT
More than one annual fact matched this metric and period.
Review the listed filing periods before grading this answer.

Metric        [metric description] ([metric])
...
CANDIDATES
Period                                     Value  Unit  Form    Filed          Accession
[period start] to [period end]  [reported value]  USD   10-K    [filing date]  [accession]
[period start] to [period end]  [reported value]  USD   10-K/A  [filing date]  [accession]
```

`MISSING FACT` lists the tags tried and the fiscal years that do exist. `ERROR` gives the reason, for
example that SEC could not be reached. `fact` exits with 0 for a reported fact, 1 for ambiguous or
missing, and 2 for an error. Add `--json` for the raw tool result.

## Reading the output

Every status is a word, so the output reads the same in any terminal, in a log file and with color off.
`fact` prints one fact block, `coverage` prints one line per lookup with its marker, `run` ends with a
`FINMCP EVAL · RUN` block that counts answers per mode, and `summarize` prints the run summary below.

| Marker | Meaning |
| --- | --- |
| `OK` | One fact matched; its value, period and filing are shown. |
| `AMBIGUOUS` | Several facts matched and disagree; no value was chosen. Check the filings before grading. |
| `MISSING` | No 10-K fact matched the metric and fiscal year, or the metric is not supported. |
| `ERROR` | The lookup or the model call failed; the message says why. |
| `WARNING` | Something to check, such as a question file without exactly 30 rows. |

Answer status in a run is `Complete` (the reply has a `FINAL ANSWER` line), `No final answer` or
`Error`. It says nothing about whether the answer is right; only your manual grade does, and it reads
`Pending` until you grade it.

Color is a light extra: section titles in muted teal (#477A78), `AMBIGUOUS` in brass (#B18A50), and
`WARNING`, `MISSING` and `ERROR` in muted rust (#A65343). Labels and values keep your terminal’s own
text color. Color is used only when writing to a terminal. Set `NO_COLOR=1` to turn it off, or
`FORCE_COLOR=1` to keep it when piping.

## Project layout

```text
finmcp-eval/
├── README.md
├── GRADING.md                 # the grading rubric; written before any grading
├── pyproject.toml             # dependencies (mcp 2.3.0, streamlit 1.68.0 pinned) and the commands
├── uv.lock                    # exact resolved versions
├── .env.example               # placeholder settings; copy to .env
├── .streamlit/config.toml     # the app: 127.0.0.1 only, usage statistics off, colors and the bundled fonts
├── .github/workflows/pages.yml  # publishes the demo page
├── demo/                      # the static demo for GitHub Pages, on made-up sample data
├── docs/images/               # app pictures on made-up preview data
├── data/
│   ├── questions_template.csv # header only
│   └── questions.csv          # your questions (currently 2 used for the first live check)
├── results/                   # results and grading files (git-ignored)
├── cache/                     # SEC JSON snapshot (git-ignored, created on first use)
├── src/finmcp_eval/
│   ├── schemas.py             # metrics, US-GAAP tag lists, strict tool argument models, tool allowlist
│   ├── facts.py               # picks one fact from a Company Facts document (pure logic, no I/O)
│   ├── sec.py                 # SEC HTTP client: host allowlist, rate limit, retries, atomic cache
│   ├── calculator.py          # allowlisted arithmetic, no eval
│   ├── server.py              # MCP server (stdio) exposing exactly the two tools
│   ├── backends.py            # Gemini, plus an optional local Ollama backend
│   ├── agent.py               # model <-> MCP adapter, tool loop, FINAL ANSWER parsing
│   ├── questions.py           # question CSV schema and validation
│   ├── app.py                 # the local app (`finmcp-app`): Questions, Runs, Evidence screens
│   ├── static/fonts/          # IBM Plex Sans and Mono (WOFF2, SIL Open Font License), served by the app
│   ├── workbench.py           # the app's logic without the browser: upload checks, runs, evidence, grades
│   ├── evaluate.py            # the `finmcp-eval` command: validate, fact, run (with resume)
│   ├── grading.py             # blind grading export/merge and the run summary (terminal and Markdown)
│   ├── display.py             # plain-text layout for the terminal: fact blocks, tables, markers
│   ├── prepare.py             # draft the question list from FinanceBench; XBRL coverage check
│   └── config.py              # settings from environment variables
└── tests/                     # pytest; no network, credentials or real model calls (app included)
```

The file names differ a little from the original plan (`server.py` rather than `mcp_server.py`, and so
on) because this repository already had a working first version with these names. The app's spec
named `evaluation.py` and `storage.py`; that work lives in the existing `evaluate.py` and `grading.py`,
plus `workbench.py` for what only the app needs.

## Demo page

<https://bdyiga.github.io/finmcp-eval/> is a static copy of the review desk for GitHub Pages. It runs no
Python, uses no API key and sends nothing anywhere; grades you give there last until you refresh. The
**Comparison** screen puts the model alone next to the model with MCP tools, question by question.

> The companies, figures, answers and grades in the demo are made up. They are not results.

`.github/workflows/pages.yml` publishes it on every change to `demo/` on `main`, once
**Settings > Pages > Source** is set to **GitHub Actions**. To see it on your computer:

```bash
bash demo/build.sh
python3 -m http.server 8000 --directory dist/demo   # then open http://127.0.0.1:8000
```

**Showing a real run later.** The demo reads the same CSV files as the app, so no conversion is needed.
Once every answer in a run is graded:

1. Copy the question CSV and the results CSV into `demo/data/`.
2. In `demo/data/about.json`, set `questions` and `run` to those file names, `sample` to `false`, `label`
   to something like `"Run of 2027-01-05"`, and remove `note` and `graded_at_start`.
3. Delete the two `sample-` files and push to `main`.

With `sample` set to `false`, the page shows your recorded grades and visitors can't change them. The
results CSV becomes public, including the model's full answers and your notes.

## Prerequisites

- [uv](https://docs.astral.sh/uv/getting-started/installation/). It installs Python 3.11+ for you if
  needed.
- A Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey).
- Your name and email for the SEC User-Agent (see "SEC contact details" below).
- **Node.js 22.19 or later**, only to run MCP Inspector during development. Everything else is Python.

## Setup

```bash
# 1. Install uv (macOS / Linux). Windows: see the uv install page.
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. Get the code and create the environment from uv.lock
git clone https://github.com/bdyiga/finmcp-eval.git
cd finmcp-eval
uv sync

# 3. Local settings (never committed)
cp .env.example .env          # Windows PowerShell: Copy-Item .env.example .env
```

Edit `.env` and set `GEMINI_API_KEY`, `SEC_CONTACT_NAME` and `SEC_CONTACT_EMAIL`. Every command below
uses `uv run --env-file .env ...`, so these are read from `.env` without any extra library.

## The local app

```bash
uv run --env-file .env finmcp-app
```

Then open <http://127.0.0.1:8501>. Run it from the project folder, so it finds `.streamlit/config.toml`,
`data/` and `results/`. It serves on `127.0.0.1` only and refuses to start its screens on any other
address; it has no login, so do not change that. Press Ctrl+C in the terminal to stop it.
It uses IBM Plex Sans and IBM Plex Mono, bundled in `src/finmcp_eval/static/fonts/` (SIL Open
Font License) and served by the app itself, so it loads no fonts from the internet.
(`uv run --env-file .env streamlit run src/finmcp_eval/app.py` does the same.)

**Questions.** Upload your question CSV (columns as in `data/questions_template.csv`, at most 1 MB),
or pick a CSV already in `data/`. The app lists any problem by row number (missing columns, blank
question text, duplicate IDs, invalid fiscal years, unsupported question types, and so on) and runs
nothing from a file with problems. An upload stays in memory; **Save a copy to the data folder**
writes it to `data/questions-<date>-<time>.csv` and never overwrites a file. Search and filter the
list on the left, and click a row (or use **Previous** and **Next**) to open a question on the right.
The correct answer sits in a closed **Reference answer** panel for you; it is never sent to the model.

**Runs.** The screens are laid out as a review desk: the question list stays on the left and the
open question fills the right, so you always see where you are and what is left. The question you
open stays open when you switch screens.

The top row of Runs holds the two scores, the answers graded, the view (**Side by side** or **Blind
grading**), **Run details** (the run picker, model, and per-mode counts) and **New comparison**.

The **New comparison** panel (it opens by itself when there are no runs or one is running) shows whether the Gemini key, model, SEC contact and settings
are set (never their values). **Run comparison** runs every question in Model alone mode, then With
MCP tools mode, one request at a time, with the same model and settings. Each answer is saved to a new
file in `results/` as soon as it arrives, so nothing finished is lost if a request fails. Set
**Questions to run** to a small number for a first trial. While it runs you see the mode and
"Question 8 of 30"; **Stop after this question** stops cleanly. Only one run can happen at a time:
refreshing the page or opening a second tab shows the same run instead of starting another.

Pick a run under **Run details** to reopen it. If it stopped early or has error rows, load the same
question CSV and press **Resume this run** (the CLI's resume, with the same rules: same model and
settings, same question text).

**Grading.** Grade from **Blind grading** first: it shows every answer in a shuffled order without
saying which mode gave it, as the CLI grading sheet does. While you grade there, the per-mode scores
and counts are hidden too (also inside **Run details**), since they would change with each grade and
give the mode away; only the total ("6 of 60 answers graded") shows.

Then use **Side by side**, the review desk. The list on the left shows each question in full, and
under it the grade in both modes and what the SEC lookup found for the tools answer (`OK`,
`AMBIGUOUS`, `MISSING` or `ERROR`); click a row to open it. It can be cut to **To grade** or
**Evidence flags**. The right side shows the question, the reference
answer, and both answers next to each other, each with its tool-call count. Under the tools answer is
one line per tool call (status, metric, value); **Source** opens that call in full in a pop-up, and
**Open the evidence** goes to the Evidence screen.

Grading is one click:

- Each answer has four grade buttons: **Correct**, **Incorrect**, **Partial** and **No answer**. A
  click saves at once (only `manual_grade` and `grader_notes` in that run's CSV change). Clicking the
  same grade again clears it.
- Once both answers to a question are graded, the desk moves on to the next question still to grade.
  A line says what was saved, with **Undo**.
- **Note**: tap a quick note (Right value, Wrong year, Wrong units, Rounding) or type your own; it is
  saved as soon as you press Enter or leave the box, and the grade is kept.
- Under each answer, a small line gives the gap to the reference, such as "4.9% below the reference"
  or "Matches the reference". It appears only when both hold exactly one number with units that can
  be read safely (percent with percent; thousands, millions and billions converted; the same currency),
  and says nothing otherwise. It is a hint for you; it never sets or suggests a grade, and the
  1% tolerance in [GRADING.md](GRADING.md) is still applied by you.

Keys (they do nothing while you are typing in a box):

| Key | What it does |
| --- | --- |
| `1` `2` `3` `4` | Correct, Incorrect, Partial, No answer, for the answer still to grade (Model alone once both are graded); the numbers show on those buttons |
| `←` `→` | Previous and next question (previous and next answer in blind grading) |
| `N` | Next question with an answer still to grade |
| `U` | Undo the last grade |
| `E` | Open the evidence for the open question |
| `Esc` | Close the source pop-up |

Grading is locked while that run is still writing. Each mode's score reads `— / 30` until every
answer in the mode is graded; the app draws no chart.

![The review desk on made-up preview data](docs/images/app-review-desk.png)
*The review desk, on made-up preview data (Test Corp, Sample Co, Example Inc are not real companies,
and these are not results).*

![Blind grading on made-up preview data](docs/images/app-blind-grading.png)
*Blind grading, on the same made-up data: one answer at a time, with no mode, tool calls or per-mode
scores shown.*

**Evidence.** The list marks each question's worst tool result. For any answer, a table gives one
line per MCP tool call, and below it each call in full: what the model asked for, and what came back,
marked **Selected fact**, **Ambiguous match**, **Missing data**, **Tool error** or **Calculated**. A
selected fact shows the metric, value (SEC's sign and units, not rescaled), unit, fiscal year and
period, filing form and date, XBRL tag, accession number, why it was chosen, and links to the filing
on EDGAR.

**Before drawing any conclusion** you need to: choose the 30 questions (see "Selecting the 30
questions"), set the Gemini key and SEC contact in `.env`, run the comparison, and grade every answer
by hand. The app shows no score until then.

## Commands

```bash
# Tests (no network, no credentials needed)
uv run pytest

# The local app, on http://127.0.0.1:8501 (see "The local app")
uv run --env-file .env finmcp-app

# Start the MCP server on stdio. It waits for an MCP client; the evaluation normally starts it for
# you. Press Ctrl+C to stop.
uv run --env-file .env finmcp-server

# Open the server in MCP Inspector (web UI). Inspector starts the server itself.
npx @modelcontextprotocol/inspector@2.12.0 uv run --env-file .env finmcp-server

# ...or use Inspector's command-line mode
npx @modelcontextprotocol/inspector@2.12.0 --cli uv run --env-file .env finmcp-server --method tools/list
npx @modelcontextprotocol/inspector@2.12.0 --cli uv run --env-file .env finmcp-server \
  --method tools/call --tool-name get_financial_fact \
  --tool-args-json '{"ticker":"MMM","metric":"capital_expenditures","fiscal_year":2018}'

# Check the question file (stops on any problem and names the row)
uv run finmcp-eval validate --questions data/questions.csv

# Look up one figure and see where it came from (see "Check a figure")
uv run --env-file .env finmcp-eval fact --ticker MMM --metric capital_expenditures --fiscal-year 2018

# XBRL coverage of the chosen questions (uses the metadata columns, not the model)
uv run --env-file .env finmcp-eval coverage --questions data/questions.csv --out results/coverage.csv

# Quick trial: first 2 questions, both modes
uv run --env-file .env finmcp-eval run --questions data/questions.csv --out results/trial.csv --limit 2

# Full run: every question in baseline mode, then in tools mode
uv run --env-file .env finmcp-eval run --questions data/questions.csv --out results/run1.csv

# Resume a stopped run, or retry rows that ended with an error: run the same command again
uv run --env-file .env finmcp-eval run --questions data/questions.csv --out results/run1.csv

# Blind grading: export a shuffled sheet, grade it, merge the grades back
uv run finmcp-eval export-grading results/run1.csv
#   -> grade results/run1.grading.csv (do not open results/run1.grading-key.csv)
uv run finmcp-eval merge-grades results/run1.csv

# Summary: scores per mode (pending until graded), paired table, tool use, coverage.
# --markdown also writes the summary as a Markdown file, baseline and tools side by side.
uv run finmcp-eval summarize results/run1.csv --coverage results/coverage.csv --markdown results/run1.summary.md
```

In PowerShell, replace the trailing `\` line continuations with a backtick (`` ` ``), or put the command
on one line.

`run` exits with code 3 and a clear message when the model API keeps refusing requests (a rate limit
or daily quota). Every finished row is already saved; run the same command later to continue.

## Selecting the 30 questions

**Source.** FinanceBench by Patronus AI. The open-source sample (150 questions) is published on
GitHub at <https://github.com/patronus-ai/financebench> (files `data/financebench_open_source.jsonl`
and `data/financebench_document_information.jsonl`) and on Hugging Face at
<https://huggingface.co/datasets/PatronusAI/financebench>. The Hugging Face dataset is tagged
**CC BY-NC 4.0**, and Patronus AI's FinanceBench page describes the sample as free for noncommercial
use. Paper: Islam et al., "FinanceBench: A New Benchmark for Financial Question Answering",
<https://arxiv.org/abs/2311.11944>. Questions and answers in `data/questions.csv` come from that
sample, are credited to Patronus AI, and are used here for noncommercial evaluation only.

**Rule (written before looking at XBRL coverage).** Proposed; confirm or change it here before step 3.

1. Go through `financebench_open_source.jsonl` in file order.
2. Keep a question only if its document is a 10-K (`doc_type` is `10K` in
   `financebench_document_information.jsonl`; `10K_ANNUAL`, `10Q`, `8K` and `EARNINGS` are out) and its
   `question_type` is `metrics-generated`.
3. Skip a kept question only if it asks for an adjusted or non-GAAP figure, or for a judgement rather
   than a number or a calculation from reported figures. Record every skip below with its reason.
4. The first 30 questions that remain are the benchmark.

**Steps.**

```bash
# 1. Download the two files from the GitHub repository above into data/financebench/
#    (that folder is git-ignored; the raw files are not committed).
# 2. Apply the mechanical part of the rule (file order, 10-K, metrics-generated):
uv run finmcp-eval draft-questions \
  --questions-jsonl data/financebench/financebench_open_source.jsonl \
  --docs-jsonl data/financebench/financebench_document_information.jsonl \
  --out data/questions_draft.csv --limit 40
# 3. In the draft, fill in ticker (or cik), metric, question_type (lookup or calculation) and
#    answer_unit; check fiscal_year; delete rows that rule step 3 skips; keep the first 30.
#    Save as data/questions.csv, run `finmcp-eval validate`, and commit it.
# 4. Only now run `finmcp-eval coverage` and record the number in the Results section.
```

Do not swap questions after seeing coverage or results. If a question has to be dropped later (for
example a broken gold answer), record it here.

**Skipped or dropped questions:** none yet.

## Question CSV

UTF-8 CSV with a header row; `data/questions_template.csv` has the header. **Only the `question`
column is ever sent to the model**, in both modes. All other columns are metadata for validation,
coverage, grading and analysis.

| Column | Required | Format | Purpose |
| --- | --- | --- | --- |
| `question_id` | yes | 1–64 letters, digits, `_`, `-`; unique | Row ID |
| `question` | yes | 1–2000 characters | The only text sent to the model |
| `correct_answer` | yes | free text (e.g. `$1577.00`) | FinanceBench gold answer, for grading |
| `answer_unit` | no | e.g. `USD millions`, `percent`, `ratio` | Grading help |
| `ticker` | yes, unless `cik` is given | e.g. `MMM`, `BRK.B` | Company |
| `cik` | no | 1–10 digits | Use when the ticker changed or the company was renamed, acquired or delisted |
| `metric` | yes | supported metric names separated by `;` | Figures the question needs |
| `fiscal_year` | yes | years separated by `;` (e.g. `2016;2017`) | The company's own fiscal year(s) |
| `doc_type` | yes | must be `10-K` | Source filing type |
| `question_type` | yes | `lookup` or `calculation` | For analysis |
| `financebench_id`, `company_name`, `notes` | no | free text | Traceability |

`finmcp-eval validate` reports every problem at once with its row number: missing required fields,
unsupported question types, duplicate IDs, invalid fiscal years, a `doc_type` other than `10-K`, and
empty question text. It warns when there are not exactly 30 questions or a metric is not supported.

**Supported metrics:** `revenue`, `cost_of_revenue`, `gross_profit`, `operating_income`,
`net_income`, `eps_diluted`, `operating_cash_flow`, `capital_expenditures`,
`depreciation_amortization`, `dividends_paid`, `total_assets`, `current_assets`, `total_liabilities`,
`current_liabilities`, `total_equity`, `cash`, `inventory`, `accounts_receivable`,
`property_plant_equipment_net`. Each metric's US-GAAP tags, in priority order, are in
`src/finmcp_eval/schemas.py`.

## Tools

### `get_financial_fact(ticker, metric, fiscal_year, cik=None)`

`metric` is an enum in the tool schema, so the model can only pick a listed metric. `fiscal_year` is
the company's own fiscal year as named in its 10-K (Walmart's FY2024 ends 2024-01-31).

1. **Company.** If `cik` is given, it is used. Otherwise the ticker is looked up in SEC's
   `company_tickers.json`. That list covers current tickers only, so a missing ticker returns an
   error that suggests passing the CIK.
2. **Data.** Fetches `https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json`, or reads it
   from the local cache.
3. **Which period.** In Company Facts, `fy` describes the filing that reported a fact, not the period
   the fact covers: a FY2022 10-K also reports FY2020 and FY2021 comparatives tagged `fy=2022`. So `fy`
   is only used to find the 10-K for the requested year; the fiscal year's end date is the **latest
   annual period end** in that filing, and facts are then matched by their own `start` and `end`
   dates and filing form. Duration facts (revenue, cash flow) must cover about one year (340–380 days,
   allowing 52/53-week years). Instant facts (assets, cash) must be balances at the fiscal year end.
4. **Which tag.** Tries the metric's US-GAAP tags in priority order, for example `Revenues`,
   `RevenueFromContractWithCustomerExcludingAssessedTax` (after ASC 606, 2018) and `SalesRevenueNet`
   (before). The tag used in the fiscal year's own 10-K wins over a higher-priority tag that only
   appears in a later filing. A lower-priority tag with a different value is listed in `alternatives`.
5. **Restatements.** The value from the fiscal year's original 10-K is returned. If a later filing
   reports a different value for the same period, `restatement_note` and `restated_values` say so.
6. **Result.** `status: "ok"` with `value` (SEC sign and raw units, e.g. dollars; never converted to
   millions or sign-flipped), `unit`, `period_type`, `period_start`, `period_end`, `fiscal_year`,
   `form`, `filed`, `accession_number`, `filing_index_url`, `tag`, `restatement_note`, and a
   `selection` block explaining the choice and its confidence.
7. `status: "ambiguous"` with **no value** when matching facts disagree (for example a 10-K and a
   10-K/A with different numbers); `status: "not_found"` with the tags tried and the fiscal years that
   exist. If no 10-K carries the fiscal-year label, annual facts ending in that calendar year are used,
   with `confidence: "medium"`.

### `calculate(operation, operands, round_to=None)`

`add`, `subtract` (a − b), `multiply`, `divide` (a / b), `percent_change` ((b − a) / |a| × 100),
`percent_of` (a / b × 100) and `average`, with optional rounding to 0–10 decimal places. Operands are
1–20 finite numbers up to 1e15 in absolute value. Strings, booleans, extra fields and unknown
operations are rejected, and division by zero is an error. There is no expression string, no `eval`
and no generated code.

## The model and the tool loop

- Shared instruction for both modes: explain briefly, then end with a last line
  `FINAL ANSWER: <number> <unit>`, or `FINAL ANSWER: UNKNOWN`. The value on that line is stored in
  `final_answer`; the full reply is kept in `answer`.
- The instruction does not mention tools, so both modes get exactly the same text. (In the first live
  run, a sentence about tools made Gemini try to call a tool in baseline mode, where none exist.)
- In tools mode the adapter turns the two MCP tools into Gemini function declarations, validates every
  requested call (name and arguments) before calling the MCP server, handles several calls in one
  response, returns the results to Gemini, and stops after 8 tool rounds. Automatic function calling in
  the Gemini SDK is off.

## Results CSV

One row per question per mode:

`run_id, run_date, question_id, question_type, question, correct_answer, answer_unit, mode, backend,
model, model_version, settings, answer, final_answer, used_tools, num_tool_calls, tool_calls,
tool_results, error, error_message, latency_seconds, manual_grade, grader_notes`

- `model_version` is the exact version string Gemini returns, when it returns one. `settings` holds
  temperature, seed, token limit and tool-round limit as JSON.
- `tool_calls` lists each call's name, validated arguments and `ok` flag; `tool_results` holds the
  matching results or errors (tools mode only).
- `error` is blank on success, or one of `backend_error`, `empty_answer`, `tool_round_limit`,
  `unexpected_tool_call`, `invalid_question`.
- Rows are written as soon as they finish. A rerun with the same `--out` skips rows that finished
  without an error and retries the rest. It refuses a file made with another model or settings.
- Text starting with `=`, `+`, `@` or a non-numeric `-` gets a leading `'`, so spreadsheet apps do not
  run it as a formula.

## Grading and reading the results

The rubric is in [GRADING.md](GRADING.md); grades are `correct`, `incorrect`, `partial` and
`no_answer` (only `correct` counts toward the score). The app's grade buttons write the same values,
and its quick notes go into `grader_notes` as plain text (for example `Wrong year; Rounding`).
`export-grading` writes a shuffled sheet with `grading_id`, `question_id`, `question`,
`correct_answer`, `answer_unit`, `final_answer` and a generic `run_note`, and no mode or tool columns.
The key that maps each `grading_id` back to its row is a separate file; leave it closed until you are
done. `merge-grades` checks every grade and changes nothing if any is invalid.

`summarize` prints the run summary. Each mode’s score reads `— / 30` until every answer in that mode
is graded. The layout below uses placeholders; it is not real output.

```text
FINMCP EVAL · RUN SUMMARY

Model alone           — / 30   [n] of 30 answers not graded yet
Model with MCP tools  — / 30   [n] of 30 answers not graded yet

Scores are pending until every answer is hand-graded.

GRADES
                Model alone  Model with MCP tools
Correct                 [n]                   [n]
Incorrect               [n]                   [n]
Partial                 [n]                   [n]
No answer               [n]                   [n]
Not graded yet          [n]                   [n]
Run errors              [n]                   [n]

RUN
Run ID        [run id]
Model         gemini · [model] · [model version]
Results       results/run1.csv
Tool use      Tools mode called a tool on [n] of [n] questions ([n] calls in all).

QUESTIONS
Question  Mode        Answer status    Manual grade
[ID]      Baseline    Complete         Pending
[ID]      With tools  Complete         Pending
```

Once both modes have grades, a paired table follows the grades (see below). With `--markdown`, the same
summary is written as a Markdown file: a score table with the two modes side by side, the paired
table, a question-by-question table with each mode’s final answer and grade next to each other, and
the run details. That table shows which mode gave each answer, so read it only after grading from the
blind sheet.

With 30 questions, a difference of 2 or 3 correct answers between the modes is likely noise. The
paired table's off-diagonal cells (questions only one mode got right) are what matter. The summary
also prints an exact McNemar p-value as a note, not as the headline.

## Reproducibility

- The SEC cache freezes a snapshot of Company Facts. Each cached file records when it was fetched
  (`_finmcp_fetched_at`, also returned by the tool as `data_fetched_at`). Keep the `cache/` folder with
  a run to reuse exactly the same data, and set `FINMCP_CACHE_TTL_DAYS=0` so it is never refetched.
- The model name, the version string Gemini returns and the settings are saved on every row.
- Temperature is 0 and a seed is set, but Gemini does not guarantee identical output on repeated runs.

## Known limitations

- FinanceBench is public, so the model may have seen these questions or answers in training. That can
  inflate the baseline.
- Some calculation questions need figures that are not in XBRL Company Facts (or use company-specific
  tags). Tools mode cannot help with those; the coverage number shows how many.
- One run per mode at temperature 0; repeated runs may still differ slightly.
- Results cover only 10-K questions about standard reported metrics.
- The tag lists cover common variations, not all of them. Banks, for example, may report revenue
  differently. Check `tool_results` when grading surprising answers.

## SEC contact details

SEC asks every automated client to identify itself with a name and contact email in the User-Agent
header ([SEC: accessing EDGAR data](https://www.sec.gov/os/accessing-edgar-data)). The values of
`SEC_CONTACT_NAME` and `SEC_CONTACT_EMAIL` are therefore **sent to the SEC on purpose** with each
request. They are not sent anywhere else.

## Gemini free tier

Which models are free, their rate limits (including small daily request limits on some models) and the
data-use terms are set by Google and **can change at any time**. Under the free-tier terms, Google may
use prompts and responses to improve its products; this project only sends public benchmark questions
and public SEC data. Check your current limits at <https://aistudio.google.com/rate-limit> and the
[pricing](https://ai.google.dev/gemini-api/docs/pricing) and [terms](https://ai.google.dev/gemini-api/terms)
pages before running. Daily quotas reset at midnight Pacific time.

A full run needs about 60 to 120 requests (one per question per mode, plus one per tool round). If your
model's daily limit is lower than that, let the run stop and resume it the next day, or choose a model
with a higher limit in `GEMINI_MODEL` before you start. Both modes must use the same model, and `run`
refuses to resume a file with a different one. No billing is set up and the code never switches models
on its own.

## Optional local fallback: Ollama

If free-tier limits get in the way, both modes can run against a local model through
[Ollama](https://ollama.com). It runs on your own machine, so there is no per-request charge, but speed
and feasibility depend on your hardware (RAM and GPU memory).

```bash
ollama pull qwen3:8b          # or another model with tool-calling support
# in .env: OLLAMA_MODEL=qwen3:8b  (OLLAMA_HOST must be a local http://127.0.0.1 or localhost URL)
uv run --env-file .env finmcp-eval run --questions data/questions.csv --out results/ollama1.csv --backend ollama
```

Do not compare a Gemini baseline with an Ollama tools run.

## Security notes

- **Secrets:** API keys and SEC contact details come only from environment variables (`.env`, which is
  git-ignored). `.env.example` holds placeholders only. Secrets are never logged, and HTTP client logging
  is turned down so request URLs and headers are not printed.
- **Least privilege for the server:** the MCP server runs as a local subprocess over **stdio only**,
  with no network listener. It is started with a fixed command (this environment's Python,
  `-m finmcp_eval.server`) and no shell. Only the SEC and cache settings are passed to it;
  **`GEMINI_API_KEY` never reaches the server.**
- **Tool allowlist:** the model is offered exactly two function declarations. Before any call, the
  adapter checks the tool name against the allowlist and validates the arguments against strict
  pydantic models (no extra fields, a ticker pattern, CIK and fiscal-year ranges, metric and operation
  enums, bounded finite numbers). Unknown tools and invalid arguments are refused and the error goes
  back to the model. At startup the evaluation checks that the server lists exactly the expected tools.
- **Untrusted input:** question text, FinanceBench files and model output are treated as data. The
  system instruction tells the model to ignore instructions inside questions. Tool results sent back to
  the model are size-capped, and model output written to CSV is protected against formula injection.
  Model output never chooses a URL, file path, command or tool outside the allowlist.
- **SEC requests:** only `https://data.sec.gov` and `https://www.sec.gov` are allowed, and redirects are
  not followed. Tickers and CIKs are validated before use, and cache file names are built from the
  numeric CIK only. Requests are spaced at least 0.15 s apart (SEC allows 10 per second), responses are
  size-capped, timeouts are set, and retries are bounded (at most 2, only for timeouts, 429 and 5xx,
  honoring `Retry-After` up to 60 s).
- **Atomic writes:** cache files, the results file on resume, and merged grades are written to a temp
  file and then swapped in with `os.replace`.
- **The local app:** Streamlit is bound to `127.0.0.1` in `.streamlit/config.toml` and by
  `finmcp-app`, and the app stops if it finds any other address. Streamlit's usage statistics are off.
  Keys stay in the Python process: the page shows only whether a setting is set. Uploads are capped at
  1 MB, checked as UTF-8 CSV, kept in memory, and never used as a file path; saved copies, results and
  the cache use names the app chooses. Question text and model output are escaped before display. A
  run happens in one background thread per app process, so a rerun, refresh or second tab cannot start
  a second evaluation, and grades cannot be saved to a file that a run is still writing.
- **Data sent to Gemini:** only public benchmark questions and public SEC data. Do not put
  confidential or private information in the question file.
