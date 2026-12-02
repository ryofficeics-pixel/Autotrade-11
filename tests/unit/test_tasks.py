"""The task-register validator enforces the DONE rule and keeps the status table honest."""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("check_tasks", ROOT / "scripts" / "check_tasks.py")
ct = importlib.util.module_from_spec(_spec)
sys.modules["check_tasks"] = ct
_spec.loader.exec_module(ct)


def task(**kw):
    base = {
        "id": "T-1",
        "title": "t",
        "module": "m",
        "priority": "P1",
        "status": "BACKLOG",
        "acceptance": ["a"],
    }
    return {**base, **kw}


def test_real_register_is_valid_and_status_table_current():
    tasks = ct.load()
    assert ct.validate(tasks) == []
    assert ct.current_table() == ct.render(tasks)


def test_done_needs_independent_review_and_evidence():
    errs = ct.validate(
        [task(status="DONE", implementation="x", tests="y", pr="#1", review="ci-only")]
    )
    assert any("DONE requires review=independent" in e for e in errs)
    ok = task(
        status="DONE",
        implementation="x",
        tests="y",
        pr="#1",
        review="independent",
        review_note="alice 2026-01-01",
    )
    assert ct.validate([ok]) == []


def test_done_without_tests_or_implementation_is_rejected():
    errs = ct.validate([task(status="DONE", review="independent", review_note="n", pr="#1")])
    assert any("implementation evidence" in e for e in errs)
    assert any("test evidence" in e for e in errs)


def test_structural_errors():
    errs = ct.validate(
        [
            task(),
            task(),
            task(id="T-2", status="WEIRD"),
            task(id="T-3", depends_on=["T-9"]),
            task(id="T-4", status="BLOCKED"),
        ]
    )
    text = "\n".join(errs)
    for needle in ("duplicate id", "not in", "unknown task", "requires blocked_by"):
        assert needle in text


def test_cycle_and_unfinished_dependency():
    errs = ct.validate([task(id="A", depends_on=["B"]), task(id="B", depends_on=["A"])])
    assert any("cycle" in e for e in errs)
    errs = ct.validate([task(id="A"), task(id="B", status="READY", depends_on=["A"])])
    assert any("unfinished" in e for e in errs)
