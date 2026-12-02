"""Validate docs/tasks.toml and keep docs/DEVELOPMENT_STATUS.md in sync with it.

    python scripts/check_tasks.py            # validate + verify the status table is current
    python scripts/check_tasks.py --render   # rewrite the table in docs/DEVELOPMENT_STATUS.md
Standard library only (tomllib)."""

from __future__ import annotations

import sys
import tomllib
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / "docs" / "tasks.toml"
STATUS_DOC = ROOT / "docs" / "DEVELOPMENT_STATUS.md"
BEGIN, END = "<!-- tasks:begin -->", "<!-- tasks:end -->"
STATES = ("BACKLOG", "READY", "IN_PROGRESS", "BLOCKED", "REVIEW", "TESTING", "DONE")
PRIORITIES = ("P0", "P1", "P2", "P3")
REVIEWS = ("none", "ci-only", "self", "independent")


def load(path: Path = REGISTER) -> list[dict]:
    return tomllib.loads(path.read_text(encoding="utf-8")).get("task", [])


def validate(tasks: list[dict]) -> list[str]:
    errors: list[str] = []
    by_id: dict[str, dict] = {}
    for t in tasks:
        tid = t.get("id", "<missing id>")
        if tid in by_id:
            errors.append(f"{tid}: duplicate id")
        by_id[tid] = t
    for tid, t in by_id.items():
        for field in ("title", "module", "priority", "status", "acceptance"):
            if not t.get(field):
                errors.append(f"{tid}: missing {field}")
        if t.get("status") not in STATES:
            errors.append(f"{tid}: status {t.get('status')!r} not in {STATES}")
            continue
        if t.get("priority") not in PRIORITIES:
            errors.append(f"{tid}: priority {t.get('priority')!r} not in {PRIORITIES}")
        if t.get("review", "none") not in REVIEWS:
            errors.append(f"{tid}: review {t.get('review')!r} not in {REVIEWS}")
        for dep in t.get("depends_on", []):
            if dep not in by_id:
                errors.append(f"{tid}: depends on unknown task {dep}")
        status = t["status"]
        if status in ("REVIEW", "TESTING", "DONE") and not t.get("implementation"):
            errors.append(f"{tid}: {status} requires implementation evidence")
        if status in ("TESTING", "DONE") and not t.get("tests"):
            errors.append(f"{tid}: {status} requires test evidence")
        if status == "DONE":
            if t.get("review") != "independent" or not t.get("review_note"):
                errors.append(
                    f"{tid}: DONE requires review=independent and a review_note (reviewer and date)"
                )
            if not t.get("pr"):
                errors.append(f"{tid}: DONE requires a commit/PR reference")
        if status == "BLOCKED" and not t.get("blocked_by"):
            errors.append(f"{tid}: BLOCKED requires blocked_by")
        if status in ("READY", "IN_PROGRESS"):
            open_deps = [
                d
                for d in t.get("depends_on", [])
                if by_id.get(d, {}).get("status") != "DONE"
                and by_id.get(d, {}).get("status") not in ("REVIEW",)
            ]
            if open_deps:
                errors.append(f"{tid}: {status} but depends on unfinished {open_deps}")
    errors += _cycles(by_id)
    return errors


def _cycles(by_id: dict[str, dict]) -> list[str]:
    errors, state = [], {}

    def visit(tid: str, path: list[str]) -> None:
        if state.get(tid) == 2 or tid not in by_id:
            return
        if state.get(tid) == 1:
            errors.append("dependency cycle: " + " -> ".join([*path, tid]))
            return
        state[tid] = 1
        for dep in by_id[tid].get("depends_on", []):
            visit(dep, [*path, tid])
        state[tid] = 2

    for tid in by_id:
        visit(tid, [])
    return errors


def render(tasks: list[dict]) -> str:
    counts = Counter(t["status"] for t in tasks)
    lines = ["| State | Tasks |", "|---|---|"]
    lines += [f"| {s} | {counts.get(s, 0)} |" for s in STATES]
    lines += [
        "",
        "| ID | Pri | State | Module | Review | PR | Title |",
        "|---|---|---|---|---|---|---|",
    ]
    order = {s: i for i, s in enumerate(STATES)}
    for t in sorted(tasks, key=lambda t: (t["priority"], order[t["status"]], t["id"])):
        lines.append(
            f"| {t['id']} | {t['priority']} | {t['status']} | {t['module']} | "
            f"{t.get('review', 'none')} | {t.get('pr', '')} | {t['title']} |"
        )
    return "\n".join(lines)


def current_table() -> str | None:
    text = STATUS_DOC.read_text(encoding="utf-8")
    if BEGIN not in text or END not in text:
        return None
    return text.split(BEGIN, 1)[1].split(END, 1)[0].strip("\n")


def main(argv: list[str]) -> int:
    tasks = load()
    errors = validate(tasks)
    if errors:
        print("\n".join(f"TASK ERROR {e}" for e in errors), file=sys.stderr)
        return 1
    table = render(tasks)
    if "--render" in argv:
        text = STATUS_DOC.read_text(encoding="utf-8")
        head, rest = text.split(BEGIN, 1)
        tail = rest.split(END, 1)[1]
        STATUS_DOC.write_text(f"{head}{BEGIN}\n{table}\n{END}{tail}", encoding="utf-8")
        print(f"rendered {len(tasks)} tasks into {STATUS_DOC.name}")
        return 0
    if current_table() != table:
        print(
            "DEVELOPMENT_STATUS.md is out of date: run `python scripts/check_tasks.py --render`",
            file=sys.stderr,
        )
        return 1
    print(f"task register ok: {len(tasks)} tasks")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
