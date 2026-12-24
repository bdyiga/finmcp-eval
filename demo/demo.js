// FinMCP Eval demo: the review desk as a static page. It reads three files in data/ and keeps every
// grade in memory only, so a refresh starts over. No key, no server, nothing is sent anywhere.
// The logic follows src/finmcp_eval/workbench.py; data/ uses the app's own question and results CSVs.
"use strict";

const MODES = ["baseline", "tools"];
const MODE_NAMES = { baseline: "Model alone", tools: "With MCP tools" };
const GRADES = [["correct", "Correct"], ["incorrect", "Incorrect"], ["partial", "Partial"], ["no_answer", "No answer"]];
const GRADE_NAMES = Object.fromEntries(GRADES);
const GRADE_TONE = { correct: "good", incorrect: "bad", partial: "mid", no_answer: "mid" };
const QUICK_NOTES = ["Right value", "Wrong year", "Wrong units", "Rounding"];
const FILTERS = { all: "All", to_grade: "To grade", flags: "Evidence flags" };
const MARKERS = { selected: "OK", calculated: "OK", ambiguous: "AMBIGUOUS", missing: "MISSING", error: "ERROR" };
const KIND_NAMES = { selected: "Selected fact", ambiguous: "Ambiguous match", missing: "Missing data",
  error: "Tool error", calculated: "Calculated" };
const MARKER_TONE = { AMBIGUOUS: "mid", MISSING: "quiet", ERROR: "bad", "Run error": "bad", Unreadable: "bad" };
const VIEWS = ["questions", "runs", "evidence", "comparison"];

let about, questions, rows, pairs, blindOrder;
let marks = {}; // "t01/baseline" -> { grade, notes }
const state = { view: "runs", focus: "", filter: "all", desk: "side", blind: 0, evMode: "tools",
  search: "", type: "all", notice: null, open: new Set() };

const $ = (sel) => document.querySelector(sel);

// ---------------------------------------------------------------- helpers

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
}

function parseCsv(text) {
  const out = [];
  let row = [], cell = "", quoted = false;
  text = text.replace(/^\uFEFF/, "");
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; }
      else if (c === '"') quoted = false;
      else cell += c;
    } else if (c === '"') quoted = true;
    else if (c === ",") { row.push(cell); cell = ""; }
    else if (c === "\n") { row.push(cell); out.push(row); row = []; cell = ""; }
    else if (c !== "\r") cell += c;
  }
  if (cell || row.length) { row.push(cell); out.push(row); }
  const [head, ...body] = out;
  return body.filter((r) => r.length === head.length).map((r) => Object.fromEntries(head.map((h, i) => [h, r[i]])));
}

/** Undo the spreadsheet-safety quote that results files put before text like '=...'. */
function plain(value) {
  return /^'[=+@\-\t\r]/.test(value) ? value.slice(1) : value;
}

function formatValue(value) {
  if (typeof value === "number") {
    return value.toLocaleString("en-US", Number.isInteger(value) ? {} : { maximumSignificantDigits: 10 });
  }
  return value == null || typeof value === "boolean" ? "" : String(value);
}

const rowKey = (r) => `${r.question_id}/${r.mode}`;
const gradeOf = (r) => marks[rowKey(r)].grade;
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const reference = (r) => [plain(r.correct_answer), plain(r.answer_unit)].filter(Boolean).join(" ");
const title = (s) => esc(s.charAt(0).toUpperCase() + s.slice(1));
const kbd = (key) => `<kbd>${key}</kbd>`;

function finalAnswer(r) {
  return r.error ? "No answer" : plain(r.final_answer) || "No FINAL ANSWER line";
}

// ---------------------------------------------------------------- the run

function pairUp(list) {
  const byId = new Map();
  for (const r of list) {
    if (!byId.has(r.question_id)) byId.set(r.question_id, { ...r, id: r.question_id, rows: {} });
    byId.get(r.question_id).rows[r.mode] = r;
  }
  return [...byId.values()];
}

const pairRows = (p) => MODES.map((m) => p.rows[m]).filter(Boolean);
const needsGrading = (p) => pairRows(p).some((r) => !gradeOf(r));
const gradedCount = () => rows.filter(gradeOf).length;

function nextToGrade(current) {
  const at = pairs.findIndex((p) => p.id === current) + 1;
  return [...pairs.slice(at), ...pairs.slice(0, at)].find((p) => p.id !== current && needsGrading(p))?.id ?? null;
}

/** The tool calls behind an answer, paired with their results. */
function evidenceFor(r) {
  if (!r || r.mode !== "tools") return [];
  let calls, results;
  try {
    calls = JSON.parse(r.tool_calls || "[]");
    results = JSON.parse(r.tool_results || "[]");
  } catch {
    return null;
  }
  if (!Array.isArray(calls) || !Array.isArray(results)) return null;
  return calls.map((call, i) => {
    const result = results[i] && typeof results[i] === "object" ? results[i] : {};
    const tool = String(call?.name ?? "");
    let kind = "error", message = "Unexpected tool.";
    if (!call?.ok || ("error" in result && Object.keys(result).length === 1)) {
      message = String(result.error || "The tool call failed.");
    } else if (tool === "get_financial_fact") {
      kind = { ok: "selected", ambiguous: "ambiguous", not_found: "missing" }[result.status] ?? "error";
      message = String(result.message ?? "");
    } else if (tool === "calculate") {
      kind = "calculated";
      message = "";
    }
    return { number: i + 1, tool, args: call?.args, kind, result, message };
  });
}

function factStatus(p) {
  const r = p.rows.tools;
  if (!r) return "";
  if (r.error) return "Run error";
  const items = evidenceFor(r);
  if (!items) return "Unreadable";
  if (!items.length) return "No calls";
  const markers = items.map((ev) => MARKERS[ev.kind]);
  return ["ERROR", "MISSING", "AMBIGUOUS"].find((m) => markers.includes(m)) ?? `${markers.length} OK`;
}

const hasFlag = (p) => pairRows(p).some((r) => r.error) || factStatus(p) in MARKER_TONE;

function filtered(which = state.filter) {
  if (which === "to_grade") return pairs.filter(needsGrading);
  return which === "flags" ? pairs.filter(hasFlag) : pairs;
}

/** Score per mode. It stays "— / N" until every answer in that mode is graded, as in the app. */
function score(mode) {
  const mine = rows.filter((r) => r.mode === mode);
  const done = mine.length && mine.every(gradeOf);
  return `${done ? mine.filter((r) => gradeOf(r) === "correct").length : "—"} / ${mine.length}`;
}

// ---------------------------------------------------------------- gap to the reference (a hint, never a grade)

const SCALES = [[/\b(percent|pct)\b|%/, "percent", 1], [/\b(trillions?|tn)\b/, "amount", 1e12],
  [/\b(billions?|bn)\b/, "amount", 1e9], [/\b(millions?|mn|mm)\b/, "amount", 1e6], [/\b(thousands?)\b/, "amount", 1e3]];

function readFigure(text) {
  text = plain(text).toLowerCase().replace(/−/g, "-");
  // No lookbehind here: older iPhones can't parse it.
  const numbers = [...text.matchAll(/(^|[^\w.])(-?)\$?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?!\w)/g)];
  if (numbers.length !== 1) return null;
  const [, , sign, whole, frac] = numbers[0];
  const found = SCALES.filter(([re]) => re.test(text));
  const currencies = new Set(text.match(/\b(usd|eur|gbp|jpy|cad|chf|cny|aud)\b|[€£¥]/g) ?? []);
  if (found.length > 1 || currencies.size > 1) return null;
  const [, kind, scale] = found[0] ?? [null, "plain", 1];
  return { value: Number(whole.replace(/,/g, "") + (frac ?? "")) * (sign ? -1 : 1) * scale, kind,
    currency: [...currencies][0] ?? "" };
}

function referenceGap(r) {
  if (r.error) return "";
  const a = readFigure(r.final_answer), ref = readFigure(`${r.correct_answer} ${r.answer_unit}`);
  if (!a || !ref || a.kind !== ref.kind || (a.currency && ref.currency && a.currency !== ref.currency)) return "";
  if (ref.value === 0 || a.value < 0 !== ref.value < 0) return "";
  const diff = Math.abs(a.value - ref.value), size = Math.abs(ref.value);
  if (diff <= size * 1e-9) return "Matches the reference";
  const side = Math.abs(a.value) > size ? "above" : "below";
  const trim = (x, places) => x.toLocaleString("en-US", { maximumFractionDigits: places });
  if (ref.kind === "percent") return `${trim(diff, 2)} points ${side} the reference`;
  const pct = (diff / size) * 100;
  return `${pct < 0.05 ? "less than 0.1" : trim(pct, 1)}% ${side} the reference`;
}

// ---------------------------------------------------------------- pieces shared by the screens

function gradeWord(r) {
  if (!r) return "";
  const g = gradeOf(r);
  return g ? `<b class="${GRADE_TONE[g]}">${GRADE_NAMES[g]}</b>` : `<b class="quiet" aria-label="not graded">—</b>`;
}

function marker(word) {
  return `<span class="mono ${MARKER_TONE[word] ?? (word.endsWith("OK") ? "good" : "quiet")}">${esc(word)}</span>`;
}

function questionList(list, second) {
  return `<ul class="list${list.length > 10 ? " long" : ""}">${list.map((p) => `<li>
    <button class="row" data-act="open" data-id="${esc(p.id)}" data-k="row-${esc(p.id)}"${p.id === state.focus ? ' aria-current="true"' : ""}>
      <span class="id">${esc(p.id)}</span><span class="q">${esc(p.question)}</span>
      <span class="meta">${second(p)}</span>
    </button></li>`).join("")}</ul>`;
}

function stepper(extra = "") {
  return `<div class="steps">
    <button class="link" data-act="step" data-by="-1" data-k="prev">Previous${kbd("←")}</button>
    <button class="link" data-act="step" data-by="1" data-k="next">Next${kbd("→")}</button>${extra}</div>`;
}

function tabs(act, options, current, label) {
  return `<div class="tabs" role="group" aria-label="${label}">${options.map(([value, name]) =>
    `<button data-act="${act}" data-value="${value}" data-k="${act}-${value}" aria-pressed="${value === current}">${name}</button>`).join("")}</div>`;
}

function more(key, title, body) {
  return `<details data-open="${esc(key)}"${state.open.has(key) ? " open" : ""}><summary>${title}</summary>${body}</details>`;
}

function answerBlock(r) {
  const failed = r.error ? `<p class="small bad">Run error: ${esc(plain(r.error_message) || r.error)}</p>` : "";
  return `<p class="label">Final answer</p><p class="figure">${esc(finalAnswer(r))}</p>${failed}`;
}

const fullAnswer = (r) => more(`full-${rowKey(r)}`, "Full answer", `<p class="full">${esc(plain(r.answer) || "(empty)")}</p>`);

function noticeLine() {
  const n = state.notice;
  if (!n || n.desk !== state.desk) return "";
  return `<p class="notice">${esc(n.text)}${n.done ? ' <a href="#comparison">See the comparison</a>' : ""}
    ${n.undo ? `<button class="link" data-act="undo" data-k="undo">Undo${kbd("U")}</button>` : ""}</p>`;
}

function gradeBlock(r, { keys }) {
  const key = rowKey(r), mark = marks[key];
  if (!about.sample) { // Real results are shown as graded; visitors can't change them.
    return `<p class="given">${gradeWord(r)}${mark.notes ? ` <span class="small">${esc(mark.notes)}</span>` : ""}</p>`;
  }
  const { tags, free } = splitNotes(mark.notes);
  return `<div class="grades" role="group" aria-label="Grade">${GRADES.map(([g, name], i) =>
    `<button data-act="grade" data-row="${esc(key)}" data-value="${g}" data-k="g-${esc(key)}-${g}" aria-pressed="${mark.grade === g}">${name}${keys ? kbd(i + 1) : ""}</button>`).join("")}</div>
  <div class="notes"><span class="label">Note</span>${QUICK_NOTES.map((t) =>
    `<button class="chip" data-act="tag" data-row="${esc(key)}" data-value="${t}" data-k="t-${esc(key)}-${t}" aria-pressed="${tags.includes(t)}">${t}</button>`).join("")}</div>
  <input class="note" data-note="${esc(key)}" data-k="n-${esc(key)}" value="${esc(free)}" placeholder="Type a note" aria-label="Note" autocomplete="off">`;
}

function splitNotes(notes) {
  const parts = notes.split(";").map((p) => p.trim()).filter(Boolean);
  return { tags: parts.filter((p) => QUICK_NOTES.includes(p)), free: parts.filter((p) => !QUICK_NOTES.includes(p)).join("; ") };
}

function joinNotes(tags, free) {
  return [...QUICK_NOTES.filter((t) => tags.includes(t)), free.trim()].filter(Boolean).join("; ");
}

function factLine(r, ev) {
  const res = ev.result;
  const what = ev.kind === "calculated" ? "calculate" : (res.metric ?? ev.args?.metric ?? ev.tool);
  const year = res.fiscal_year ?? ev.args?.fiscal_year;
  const value = ev.kind === "calculated" ? res.result
    : ev.kind === "ambiguous" ? plural((res.candidates ?? []).length, "candidate") : res.value;
  return `<li>${marker(MARKERS[ev.kind])}<span class="what">${esc(what)}${year ? ` FY${esc(year)}` : ""}</span>
    <span class="mono val">${esc(formatValue(value))}</span>
    <button class="link" data-act="source" data-row="${esc(rowKey(r))}" data-n="${ev.number}" data-k="s-${esc(rowKey(r))}-${ev.number}" aria-label="Source of ${esc(what)}">Source</button></li>`;
}

const fields = (list) => `<dl class="fields">${list.filter(([, v]) => v).map(([k, v]) =>
  `<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl>`;

/** One tool call in full: in the Source pop-up and on the Evidence screen. */
function callDetail(ev, heading) {
  const r = ev.result;
  let body = "";
  if (ev.kind === "selected") {
    body = fields([
      ["Company", [r.company_name, r.ticker].filter(Boolean).join(" · ")],
      ["Value", [formatValue(r.value), r.unit].filter(Boolean).join(" ")],
      ["Period", r.period_start ? `${r.period_start} to ${r.period_end}` : r.period_end],
      ["Filing", [r.form, r.filed && `filed ${r.filed}`].filter(Boolean).join(", ")],
      ["XBRL tag", [r.taxonomy, r.tag].filter(Boolean).join(":")],
      ["Accession number", r.accession_number],
    ]);
    if (r.selection?.explanation) body += `<p class="small">Why this fact: ${esc(r.selection.explanation)}</p>`;
    if (r.restatement_note) body += `<p class="small mid">Possible restatement: ${esc(r.restatement_note)}</p>`;
    const links = [["Filing index on EDGAR", r.filing_index_url], ["Company Facts data", r.source_url]]
      .filter(([, url]) => /^https:\/\/(www|data)\.sec\.gov\/[A-Za-z0-9/._-]*$/.test(url ?? ""));
    if (links.length) body += `<p>${links.map(([name, url]) => `<a href="${esc(url)}" rel="noreferrer">${name}</a>`).join(" · ")}</p>`;
  } else if (ev.kind === "ambiguous") {
    body = `<p>${esc(ev.message || "Several values match; none was chosen.")}</p>` + (r.candidates ?? []).map((c) => fields([
      ["Value", formatValue(c.value)],
      ["Filing", [c.form, c.filed && `filed ${c.filed}`].filter(Boolean).join(", ")],
      ["Accession number", c.accession_number],
    ])).join("");
  } else if (ev.kind === "missing") {
    body = `<p>${esc(ev.message || "No matching fact.")}</p>`;
    if (r.available_fiscal_years?.length) body += `<p class="small">Years with data: ${esc(r.available_fiscal_years.slice(-12).join(", "))}</p>`;
  } else if (ev.kind === "calculated") {
    body = `<p class="mono wrap">${esc(r.expression)} = <b>${esc(formatValue(r.result))}</b></p>`;
  } else {
    body = `<p>${esc(ev.message)}</p>`;
  }
  const args = ev.args && typeof ev.args === "object" ? Object.entries(ev.args) : [];
  const asked = args.length ? `<p class="small">Asked for: <span class="mono">${esc(args.map(([k, v]) =>
    `${k}=${Array.isArray(v) ? v.join(", ") : v}`).join(" · "))}</span></p>` : "";
  return `<div class="call"><div class="call-head">${heading}${marker(MARKERS[ev.kind])}<span class="small">${KIND_NAMES[ev.kind]}</span></div>${body}${asked}</div>`;
}

// ---------------------------------------------------------------- screens

function runsView() {
  const graded = gradedCount(), blind = state.desk === "blind";
  const scores = MODES.map((m) => `<div class="score"><span class="label">${MODE_NAMES[m]}</span><span class="num">${score(m)}</span></div>`).join("");
  // Blind grading hides the scores: they would move with each grade and give the mode away.
  return `<section class="bar">${blind ? "" : `<div class="scores">${scores}</div>`}
    <div class="progress"><label class="label" for="graded">${graded} of ${rows.length} answers graded</label>
      <progress id="graded" max="${rows.length}" value="${graded}"></progress></div>
    ${about.sample ? tabs("desk", [["side", "Side by side"], ["blind", "Blind grading"]], state.desk, "View") +
      '<button class="link" data-act="reset" data-k="reset">Reset</button>' : ""}
  </section>${blind ? blindView() : deskView()}`;
}

function deskView() {
  const list = filtered();
  const filters = tabs("filter", Object.entries(FILTERS).map(([f, name]) => [f, `${name} ${filtered(f).length}`]), state.filter, "Show");
  const aside = `<div class="side">${filters}${questionList(list, (p) =>
    `<span>Alone ${gradeWord(p.rows.baseline)}</span><span>Tools ${gradeWord(p.rows.tools)}</span>${marker(factStatus(p))}`)}</div>`;
  if (!list.length) {
    return `<div class="desk">${aside}<div class="detail" id="detail">${noticeLine()}<p class="empty">${
      state.filter === "to_grade" ? 'Every answer is graded. <a href="#comparison">See the comparison</a>' : "Nothing here."}</p></div></div>`;
  }
  const p = list.find((x) => x.id === state.focus) ?? list[0];
  const keysFor = activeMode(p), next = nextToGrade(p.id);
  const extra = about.sample ? `<button class="main" data-act="next" data-k="next-grade"${next ? "" : " disabled"}>Next to grade${kbd("N")}</button>` : "";
  const answers = MODES.map((m) => {
    const r = p.rows[m];
    if (!r) return `<section class="answer"><h3>${MODE_NAMES[m]}</h3><p class="small">Not run yet.</p></section>`;
    const items = evidenceFor(r) ?? [], gap = referenceGap(r);
    return `<section class="answer"><div class="answer-head"><h3>${MODE_NAMES[m]}</h3>
        <span class="small">${items.length ? plural(items.length, "tool call") : "No tool calls"}</span></div>
      ${answerBlock(r)}
      <p class="small gap${gap === "Matches the reference" ? " good" : ""}">${gap}</p>
      ${items.length ? `<ul class="facts">${items.map((ev) => factLine(r, ev)).join("")}</ul>` : ""}
      ${gradeBlock(r, { keys: m === keysFor })}
      ${fullAnswer(r)}</section>`;
  }).join("");
  return `<div class="desk">${aside}<div class="detail" id="detail">
    <div class="detail-head"><span class="mono quiet">${esc(p.id)} · ${title(p.question_type)}</span>${stepper(extra)}</div>
    <h2>${esc(p.question)}</h2>
    <p class="ref"><span class="small">Reference, not sent to the model</span> <span class="mono">${esc(reference(p))}</span></p>
    ${noticeLine()}
    <div class="answers">${answers}</div></div></div>`;
}

/** The answer the number keys grade: the first one not graded yet, else Model alone. */
function activeMode(p) {
  return MODES.find((m) => p.rows[m] && !gradeOf(p.rows[m])) ?? MODES.find((m) => p.rows[m]);
}

function blindView() {
  const i = state.blind, r = blindOrder[i], gap = referenceGap(r);
  return `<div class="detail blind" id="detail">
    <div class="detail-head"><span>Answer ${i + 1} of ${blindOrder.length}<span class="quiet"> · which mode gave it is hidden</span></span>${stepper()}</div>
    <h2>${esc(r.question)}</h2>
    <p class="ref"><span class="small">Reference</span> <span class="mono">${esc(reference(r))}</span></p>
    ${noticeLine()}
    <section class="answer">${answerBlock({ ...r, error_message: "no answer", error: r.error && "no answer" })}
      <p class="small gap">${gap}</p>${gradeBlock(r, { keys: true })}</section></div>`;
}

function evidenceView() {
  const p = pairs.find((x) => x.id === state.focus), r = p.rows[state.evMode];
  const items = evidenceFor(r);
  const calls = !r ? '<p class="empty">Not run yet.</p>'
    : state.evMode === "baseline" ? '<p class="empty">The model answered alone, so there are no sources to check.</p>'
    : items === null ? '<p class="empty">This tool record could not be read.</p>'
    : items.length ? items.map((ev) => callDetail(ev, `<h3><span class="quiet">${ev.number}</span> ${esc(ev.tool)}</h3>`)).join("")
    : '<p class="empty">The model answered without calling a tool.</p>';
  return `<div class="desk"><div class="side">${questionList(pairs, (x) => marker(factStatus(x)))}</div>
    <div class="detail" id="detail">
      <div class="detail-head">${tabs("evmode", MODES.map((m) => [m, MODE_NAMES[m]]), state.evMode, "Mode")}${stepper()}</div>
      <h2>${esc(p.question)}</h2>${r ? answerBlock(r) + fullAnswer(r) : ""}${calls}</div></div>`;
}

function shownQuestions() {
  const words = state.search.toLowerCase().split(/\s+/).filter(Boolean);
  return questions.filter((q) => (state.type === "all" || q.question_type === state.type) && words.every((w) =>
    [q.id, q.question, q.company_name, q.ticker, q.metric, q.fiscal_year].join(" ").toLowerCase().includes(w)));
}

function questionsView() {
  const list = shownQuestions();
  const q = list.find((x) => x.id === state.focus) ?? list[0];
  const detail = !q ? '<p class="empty">No matches. Try other words or another type.</p>' : `
    <div class="detail-head"><span class="mono quiet">${esc(q.id)} · ${title(q.question_type)}</span>${stepper()}</div>
    <h2>${esc(q.question)}</h2>
    ${fields([["Company", [q.company_name, q.ticker].filter(Boolean).join(" · ")], ["Metric", q.metric.replace(/;/g, ", ")],
      ["Fiscal year", q.fiscal_year.replace(/;/g, ", ")]])}
    ${more(`ref-${q.id}`, "Reference answer", `<p class="mono">${esc(reference(q))}</p><p class="small">Never sent to the model.</p>`)}
    ${pairs.some((p) => p.id === q.id) ? '<p><a href="#runs">See both answers</a></p>' : ""}`;
  return `<div class="desk"><div class="side">
      <input class="search" id="search" data-k="search" type="search" value="${esc(state.search)}" placeholder="Search" aria-label="Search questions" autocomplete="off">
      ${tabs("type", [["all", "All"], ["lookup", "Lookup"], ["calculation", "Calculation"]], state.type, "Type")}
      ${questionList(list, (x) => `<span>${esc(x.company_name || x.ticker)}</span><span>FY${esc(x.fiscal_year.replace(/;/g, ", "))}</span>`)}</div>
    <div class="detail" id="detail">${detail}</div></div>`;
}

function comparisonView() {
  const left = rows.length - gradedCount();
  const both = pairs.filter((p) => MODES.every((m) => p.rows[m]));
  const right = (p, m) => gradeOf(p.rows[m]) === "correct";
  const count = (a, t) => both.filter((p) => right(p, "baseline") === a && right(p, "tools") === t).length;
  const split = left ? "" : `<dl class="split">
    <div><dt>Both correct</dt><dd>${count(true, true)}</dd></div>
    <div><dt>Only with tools</dt><dd>${count(false, true)}</dd></div>
    <div><dt>Only model alone</dt><dd>${count(true, false)}</dd></div>
    <div><dt>Neither</dt><dd>${count(false, false)}</dd></div></dl>`;
  const todo = left ? `<div class="todo"><p>Scores appear once every answer is graded. ${plural(left, "answer")} to go.</p>
    ${about.sample ? `<a class="main" href="#runs">Grade them</a>
    <button class="link" data-act="fill" data-k="fill">Fill in sample grades</button>` : ""}</div>` : "";
  const cell = (p, m) => p.rows[m] ? `<td data-label="${MODE_NAMES[m]}"><span class="mono">${esc(finalAnswer(p.rows[m]))}</span>${gradeWord(p.rows[m])}</td>` : "<td></td>";
  return `<section class="compare">
    <h2>With and without MCP tools</h2>
    <p class="lead">The same model answers the same questions twice: alone, then with an SEC lookup and a calculator.</p>
    ${about.note ? `<p class="sample">${esc(about.note)}</p>` : ""}
    <div class="big">${MODES.map((m) => `<div class="score"><span class="label">${MODE_NAMES[m]}</span><span class="num">${score(m)}</span><span class="small">correct</span></div>`).join("")}</div>
    ${split}${todo}
    <table><thead><tr><th scope="col">Question</th><th scope="col">Reference</th>${MODES.map((m) => `<th scope="col">${MODE_NAMES[m]}</th>`).join("")}</tr></thead>
    <tbody>${pairs.map((p) => `<tr><th scope="row"><button class="link" data-act="desk-open" data-id="${esc(p.id)}" data-k="c-${esc(p.id)}">${esc(p.question)}</button></th>
      <td data-label="Reference"><span class="mono">${esc(reference(p))}</span></td>${MODES.map((m) => cell(p, m)).join("")}</tr>`).join("")}</tbody></table>
  </section>`;
}

const SCREENS = { questions: questionsView, runs: runsView, evidence: evidenceView, comparison: comparisonView };

function render({ toDetail = false } = {}) {
  const active = document.activeElement, key = active?.dataset?.k;
  const caret = active?.matches?.("input") ? active.selectionStart : null;
  $("#main").innerHTML = SCREENS[state.view]();
  for (const a of document.querySelectorAll("#nav a")) {
    if (a.hash === `#${state.view}`) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  if (key) {
    const again = document.querySelector(`[data-k="${CSS.escape(key)}"]`);
    again?.focus({ preventScroll: true });
    if (again && caret !== null) again.setSelectionRange(caret, caret);
  }
  // On a phone the list sits above the question, so bring the question into view when it changes.
  if (toDetail && matchMedia("(max-width: 900px)").matches) $("#detail")?.scrollIntoView();
}

// ---------------------------------------------------------------- actions

function say(text) {
  $("#live").textContent = text;
}

function currentIds() {
  if (state.view === "runs") return filtered().map((p) => p.id);
  if (state.view === "questions") return shownQuestions().map((q) => q.id);
  return pairs.map((p) => p.id);
}

function step(by) {
  if (state.view === "runs" && state.desk === "blind") {
    state.blind = (state.blind + by + blindOrder.length) % blindOrder.length;
  } else {
    const ids = currentIds();
    if (!ids.length) return;
    const at = Math.max(ids.indexOf(state.focus), 0);
    state.focus = ids[(at + by + ids.length) % ids.length];
  }
  state.notice = null;
  render({ toDetail: true });
}

function setGrade(key, value) {
  const mark = marks[key], [id, mode] = [key.slice(0, key.lastIndexOf("/")), key.slice(key.lastIndexOf("/") + 1)];
  const undo = { key, grade: mark.grade, focus: state.focus, blind: state.blind, filter: state.filter };
  const blind = state.desk === "blind";
  const cleared = mark.grade === value; // A second click on the same grade clears it.
  mark.grade = cleared ? "" : value;
  const where = blind ? `answer ${state.blind + 1}` : `${MODE_NAMES[mode]} on ${id}`;
  let text = cleared ? `Cleared the grade for ${where}.` : `${GRADE_NAMES[value]} for ${where}.`, moved = false;
  const done = gradedCount() === rows.length;
  state.focus = id;
  if (!cleared && !done) {
    if (blind) {
      const order = blindOrder.map((_, j) => (state.blind + 1 + j) % blindOrder.length);
      state.blind = order.find((j) => !gradeOf(blindOrder[j]));
      moved = true;
    } else if (!needsGrading(pairs.find((p) => p.id === id))) {
      state.focus = nextToGrade(id);
      text += ` Now on ${state.focus}.`;
      moved = true;
    }
    if (!filtered().some((p) => p.id === state.focus)) state.filter = "all";
  }
  state.notice = { text: done && !cleared ? "All answers graded." : text, undo, desk: state.desk, done: done && !cleared };
  render({ toDetail: moved });
  say(state.notice.text);
}

function undoGrade() {
  const undo = state.notice?.undo;
  if (!undo) return;
  marks[undo.key].grade = undo.grade;
  Object.assign(state, { focus: undo.focus, blind: undo.blind, filter: undo.filter });
  state.notice = { text: "Undone.", desk: state.desk };
  render({ toDetail: true });
  say("Undone. The grade is back as it was.");
}

function goNext() {
  const next = nextToGrade(state.focus);
  if (!next) return;
  state.focus = next;
  if (!filtered().some((p) => p.id === next)) state.filter = "all";
  state.notice = null;
  render({ toDetail: true });
}

function showSource(key, number) {
  const r = rows.find((x) => rowKey(x) === key), ev = evidenceFor(r)[number - 1], box = $("#source");
  box.innerHTML = `${callDetail(ev, `<h3 id="source-title">${esc(ev.tool)}</h3>`)}
    <button class="link close" data-act="close">Close${kbd("Esc")}</button>`;
  box.showModal();
}

/** Grades as the page opens: a few in the sample, all of them for real results. */
function startMarks() {
  const shown = about.sample ? new Set(about.graded_at_start ?? []) : null;
  marks = Object.fromEntries(rows.map((r) => {
    const on = !shown || shown.has(rowKey(r));
    return [rowKey(r), { grade: on && r.manual_grade in GRADE_NAMES ? r.manual_grade : "", notes: on ? plain(r.grader_notes) : "" }];
  }));
  Object.assign(state, { filter: "all", blind: 0, notice: null });
  state.blind = Math.max(blindOrder.findIndex((r) => !gradeOf(r)), 0);
  state.focus = (pairs.find(needsGrading) ?? pairs[0]).id;
}

const ACTIONS = {
  open: (d) => { state.focus = d.id; state.notice = null; render({ toDetail: true }); },
  step: (d) => step(Number(d.by)),
  next: goNext,
  filter: (d) => {
    state.filter = d.value;
    const ids = currentIds();
    if (ids.length && !ids.includes(state.focus)) state.focus = ids[0];
    render();
  },
  desk: (d) => { state.desk = d.value; state.notice = null; render(); },
  evmode: (d) => { state.evMode = d.value; render(); },
  type: (d) => { state.type = d.value; render(); },
  grade: (d) => setGrade(d.row, d.value),
  undo: undoGrade,
  tag: (d) => {
    const { tags, free } = splitNotes(marks[d.row].notes);
    marks[d.row].notes = joinNotes(tags.includes(d.value) ? tags.filter((t) => t !== d.value) : [...tags, d.value], free);
    render();
  },
  source: (d) => showSource(d.row, Number(d.n)),
  close: () => $("#source").close(),
  reset: () => { startMarks(); render(); say("The sample is back as it was."); },
  fill: () => {
    for (const r of rows) if (!gradeOf(r)) {
      marks[rowKey(r)] = { grade: r.manual_grade, notes: marks[rowKey(r)].notes || plain(r.grader_notes) };
    }
    state.notice = null;
    render();
    say("Sample grades filled in.");
  },
  "desk-open": (d) => { Object.assign(state, { focus: d.id, desk: "side", filter: "all", notice: null }); location.hash = "runs"; },
};

document.addEventListener("click", (e) => {
  if (e.target.id === "source") return e.target.close(); // A click on the backdrop.
  const button = e.target.closest("[data-act]");
  if (button) ACTIONS[button.dataset.act](button.dataset);
});

document.addEventListener("input", (e) => {
  const key = e.target.dataset.note;
  if (key) marks[key].notes = joinNotes(splitNotes(marks[key].notes).tags, e.target.value);
  else if (e.target.id === "search") { state.search = e.target.value; render(); }
});

document.addEventListener("toggle", (e) => {
  const key = e.target.dataset?.open;
  if (key) state.open[e.target.open ? "add" : "delete"](key);
}, true);

document.addEventListener("keydown", (e) => {
  if (!rows || e.ctrlKey || e.metaKey || e.altKey || e.target.matches("input") || $("#source").open) return;
  const key = e.key.toLowerCase(), desk = state.view === "runs";
  if ((key === "arrowleft" || key === "arrowright") && state.view !== "comparison") step(key === "arrowleft" ? -1 : 1);
  else if (desk && key === "e" && state.desk === "side") { state.evMode = "tools"; location.hash = "evidence"; }
  else if (!desk || !about.sample) return;
  else if (key === "u") undoGrade();
  else if (key === "n" && state.desk === "side") goNext();
  else if (/^[1-4]$/.test(key)) {
    const p = filtered().find((x) => x.id === state.focus);
    const row = state.desk === "blind" ? blindOrder[state.blind] : p && p.rows[activeMode(p)];
    if (row) setGrade(rowKey(row), GRADES[key - 1][0]);
  } else return;
  e.preventDefault();
});

function openScreen() {
  const wanted = location.hash.slice(1);
  state.view = VIEWS.includes(wanted) ? wanted : "runs";
  if (state.view !== "questions" && !pairs.some((p) => p.id === state.focus)) state.focus = pairs[0].id;
  if (state.view === "runs" && !filtered().some((p) => p.id === state.focus)) state.filter = "all";
  render();
  scrollTo(0, 0);
}

// ---------------------------------------------------------------- start

async function load(name) {
  const res = await fetch(`data/${name}`);
  if (!res.ok) throw new Error(`data/${name}: ${res.status}`);
  return res.text();
}

/** A fixed shuffle, so blind grading shows the answers in the same mixed order every time. */
function shuffled(list) {
  const hash = (s) => { let h = 2166136261; for (const c of s) h = Math.imul(h ^ c.charCodeAt(0), 16777619); return h >>> 0; };
  return [...list].sort((a, b) => hash(`${rowKey(a)}#`) - hash(`${rowKey(b)}#`));
}

async function start() {
  about = JSON.parse(await load("about.json"));
  const [q, r] = await Promise.all([load(about.questions), load(about.run)]);
  questions = parseCsv(q).map((x) => ({ ...x, id: x.question_id }));
  rows = parseCsv(r);
  pairs = pairUp(rows);
  blindOrder = shuffled(rows);
  $("#label").textContent = about.label ?? "";
  startMarks();
  addEventListener("hashchange", openScreen);
  openScreen();
}

start().catch((err) => {
  console.error(err);
  $("#main").innerHTML = '<p class="empty">The demo data could not be loaded. Refresh to try again.</p>';
});
