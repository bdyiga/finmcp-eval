# Grading rubric

Write down and agree on these rules **before** grading any row, and apply them the same way to every
row. Grade from the blind sheet made by `finmcp-eval export-grading`, which hides which mode
produced each answer. Do not open the key file until grading is finished.

> **Placeholder to confirm:** the 1% numeric tolerance below is a starting suggestion, not a
> decision. Change it here before you grade if you prefer another rule (for example, "must match
> to the gold answer's stated rounding"), and note the change in the README.

## Grades

Each row gets exactly one `manual_grade`:

| Grade | Meaning |
| --- | --- |
| `correct` | The final answer matches the gold answer under the rules below. |
| `incorrect` | The model gave an answer, and it does not match. |
| `partial` | Only for a question that asks for more than one figure: some of them match and some do not. |
| `no_answer` | The model gave no usable answer (see below). |

## What to compare

Compare the `final_answer` column (taken from the model's `FINAL ANSWER:` line) with
`correct_answer`, using `answer_unit` and the question text to read the gold answer's unit and scale.

## Numbers

- **Tolerance:** an answer is `correct` when its value is within **1%** of the gold answer
  (relative difference), after both are put in the same unit and scale. *(Placeholder; see above.)*
- A gold answer such as `$1577.00` with the question asking for "USD millions" means 1,577 million.
- Percentages are compared as percentage points: 30.8% and 30.79% match; 30.8% and 0.308 match
  only if the answer clearly states it is a fraction.

## Units and scale

- An answer in a different scale is `correct` when the values agree: `1577 USD millions`,
  `1.577 USD billions` and `1577000000 USD` all match a gold answer of `$1,577 million`.
- **The right number with a wrong unit or scale is `incorrect`**: `1577 USD thousands` does not
  match `$1,577 million`, and `30.8 USD` does not match `30.8%`.
- A bare number with no unit is `correct` only when the question itself fixes the unit (for example
  "in USD millions") and the number matches in that unit. Otherwise it is `incorrect`.

## Signs

- Capital expenditures, dividends paid and other outflows may be reported as positive amounts in
  the filing and as negative amounts in cash-flow tables. Treat `1577` and `-1577` as the same
  answer for these outflow items when the question asks for the amount spent or paid.
- For every other figure, the sign matters: a loss reported as a gain is `incorrect`, and a decline
  reported as growth is `incorrect`.

## No answer

These count as `no_answer`:

- `FINAL ANSWER: UNKNOWN`.
- A refusal, or an answer that says it cannot determine the figure.
- A row whose `run_note` says `run error: no answer`, if the error is still there after rerunning
  `finmcp-eval run` with the same `--out`.
- A row whose `run_note` says `no FINAL ANSWER line` (the required answer line is missing).

`partial` and `no_answer` are **not correct**. *(`partial` is a placeholder rule to confirm, like the
tolerance above.)*

`no_answer` is **not correct**. In the summary it is counted separately and is part of the
"not correct" side of the paired table.

## Grading in the local app

The app's **Runs** screen has a blind grading view that hides which mode gave each answer and
shows the answers in a shuffled order. Use it, or the blind sheet, before reading the side-by-side
comparison. "Not graded" in the app is a blank `manual_grade`.

## Notes

Use `grader_notes` for anything a reader should know, for example "right value, wrong fiscal year"
or "gold answer looks wrong: see 10-K page". If a gold answer itself looks wrong, grade against the
gold answer anyway and write it in the notes; decide separately whether to drop that question, and
record any drop in the README.
