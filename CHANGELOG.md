# Changelog

## Unreleased
- Add: `autotrade db prune` + `AUTOTRADE_RETENTION_DAYS` (operational tables only; floor keeps gate evidence); run by the maintenance unit (T-031).
- Add: backtest/paper execution-default parity test (T-032).

## eng-workflow-improvement (PR #14)
- Add: Hypothesis property tests (sizing, ledger, execution, parsing, redaction); CI profile + weekly deep profile.
- Add: task register `docs/tasks.toml`, validator `scripts/check_tasks.py`, status/rules/architecture/roadmap docs.
- Add: CI coverage gate (94%), wheel build smoke test, pip-audit job, task check.
- Fix: entries no longer fill when pool liquidity is already below the signal's floor (paper broker + backtester).
- Fix: secret redaction covers header dicts, Bearer/Basic, JSON-style secrets.
- Change: pytest 9.2.0 (PYSEC-2026-1845), shared `domain/rules.py`, removed two `type: ignore`.

## Merged milestones (all CI-only reviewed)
- #13 optional Claude Haiku veto-only advisor
- #12 fix wSOL sell probe + request-scoped 4xx health scoring
- #11 Jupiter sell-route check (ruleset m2-2)
- #10 Token-2022 extension analysis, readiness gate, draft M8 pre-registration
- #9 M7 operations; #8 M6 paper broker/ledger; #7 M5 backtester
- #6 M4 risk gate; #5 M3 features/signals; #4 M2 discovery/safety
- #3 DEX data sources; #2 data foundation
