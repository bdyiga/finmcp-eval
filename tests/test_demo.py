"""The static demo in demo/: its data must stay in the app's own file formats, and its page must be self-contained."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from finmcp_eval import workbench as wb
from finmcp_eval.evaluate import MODES, read_results
from finmcp_eval.questions import load_questions

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo"


@pytest.fixture(scope="module")
def about():
    return json.loads((DEMO / "data" / "about.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def rows(about):
    return read_results(DEMO / "data" / about["run"])


def test_demo_data_uses_the_app_formats(about, rows):
    questions, _ = load_questions(DEMO / "data" / about["questions"])
    by_id = {q.question_id: q for q in questions}
    assert {(r["question_id"], r["mode"]) for r in rows} == {(q, m) for q in by_id for m in MODES}
    for r in rows:
        assert r["question"] == by_id[r["question_id"]].question
        assert r["correct_answer"] == by_id[r["question_id"]].correct_answer
        assert r["manual_grade"] in wb.GRADE_NAMES
        assert wb.evidence_for(r)[1] == ""
    keys = {f"{r['question_id']}/{r['mode']}" for r in rows}
    assert set(about.get("graded_at_start", [])) <= keys


def test_sample_data_is_labelled_and_made_up(about, rows):
    if not about["sample"]:
        pytest.skip("the demo shows a real run")
    assert "not results" in about["label"]
    assert {r["run_id"] for r in rows} == {"sample"}
    text = (DEMO / "data" / about["run"]).read_text(encoding="utf-8")
    assert "sec.gov" not in text  # Made-up filings must not link to real ones.


def test_page_works_under_a_subpath_and_loads_nothing_from_other_sites():
    html = (DEMO / "index.html").read_text(encoding="utf-8")
    css = (DEMO / "demo.css").read_text(encoding="utf-8")
    js = (DEMO / "demo.js").read_text(encoding="utf-8")
    loaded = re.findall(r'(?:src|<link[^>]*href)="([^"]+)"', html) + re.findall(r'url\("([^"]+)"\)', css)
    assert loaded and all(not re.match(r"/|https?:", u) for u in loaded)
    assert "fetch(`data/${name}`)" in js and js.count("fetch(") == 1


def test_build_script_puts_every_file_in_place(tmp_path):
    out = ROOT / "dist" / "demo"
    subprocess.run(["bash", str(DEMO / "build.sh")], check=True, capture_output=True, cwd=tmp_path)
    css = (out / "demo.css").read_text(encoding="utf-8")
    for name in ["index.html", "demo.js", "favicon.svg", "data/about.json", *re.findall(r'url\("([^"]+)"\)', css)]:
        assert (out / name).is_file(), name
