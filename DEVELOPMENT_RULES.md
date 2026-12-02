# Development rules

Adopted from superpowers, mattpocock/skills, spec-kit and ponytail only where they fix a demonstrated problem here.

## Safety invariants (never relax)
- PAPER only. No keys, seed phrases, signing, broadcasting, wallet connection, fund transfer.
- AI may only add caution; it cannot override risk policy.
- Ingestion never triggers trading. Unknown/invalid critical data -> reject.
- No secrets in logs, reports, DB, test artifacts (`tests/integration/test_secret_hygiene.py`).

## Task flow
`BACKLOG -> READY -> IN_PROGRESS -> REVIEW/TESTING -> DONE` (+ `BLOCKED`). Register: `docs/tasks.toml`.
- Every change maps to a task ID (commit/PR cites it).
- `DONE` requires: implementation ref, passing-test evidence, `review = "independent"` + `review_note` (reviewer, date). Enforced by `scripts/check_tasks.py`.
- AI/self review is at most `self`; CI-only merges stay `REVIEW`.

## Evidence before claims
- Run the command, read the output, then state the result. Never claim "passes" unrun.
- A fix starts with root cause (systematic debugging), not a guess.

## Tests
- TDD for critical logic (risk, sizing, ledger, execution model, safety rules): failing test first.
- Invariants go in `tests/property` (Hypothesis); a counterexample becomes a regression test.
- Changing trading behaviour requires written justification + regression test + task entry.

## Changes
- Small, reviewable diffs; no rewrites without evidence; reuse before adding; no new dependency or framework without a demonstrated need.
- Risky changes on an isolated branch; merge only on green CI.
- Rollback: `git revert <merge-sha>` (no data migration is ever destructive; migrations are forward-only and checksummed - restore DB from `autotrade ops backup` if needed, see docs/RUNBOOK.md).
- Specs (spec-kit style) only for risky features: write acceptance criteria into the task first.

## Not adopted
- beads (graph tracker, heavy for ~30 tasks), sandcastle (multi-agent orchestration), spec-kit CLI. Revisit at ~50 open tasks or parallel-agent need (T-029).
