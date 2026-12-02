# Development status

Mode: **PAPER only**. No live path, signing, broadcasting or wallet code exists.
Source of truth for tasks: [`tasks.toml`](tasks.toml) (validated in CI by `scripts/check_tasks.py`).
The table below is generated: `python scripts/check_tasks.py --render`.

## Honest state
- M1-M8 tooling + optional AI advisor are merged to `main` (PRs #2-#13). Each passed CI only; **no independent human review** -> tasks are `REVIEW`, not `DONE`.
- Not demonstrated: multi-day unattended run, meaningful backtest (no real history), live Anthropic/Birdeye calls, edge.
- Verification evidence (re-run before every merge): `ruff check`, `ruff format --check`, `mypy`, `pytest --cov` (gate 94%, measured 96%), `scripts/scan_secrets.py`, `pip-audit`, wheel smoke test. CI runs all on Python 3.12/3.13.

## Tasks
<!-- tasks:begin -->
| State | Tasks |
|---|---|
| BACKLOG | 5 |
| READY | 2 |
| IN_PROGRESS | 0 |
| BLOCKED | 5 |
| REVIEW | 18 |
| TESTING | 2 |
| DONE | 0 |

| ID | Pri | State | Module | Review | PR | Title |
|---|---|---|---|---|---|---|
| T-020 | P0 | BLOCKED | risk/paper | none |  | Independent human review of risk gate, paper broker/ledger and execution model |
| T-021 | P0 | BLOCKED | ops | none |  | Supervised long data collection (ingest --watch for at least 7 days) |
| T-022 | P0 | BLOCKED | ops/risk | none |  | Freeze the M8 pre-registration and set FX, edge hypothesis and budgets |
| T-034 | P0 | BLOCKED | data/providers | none |  | Verify Token-2022 jsonParsed shape against live RPC (extensions omitted vs [] and account space 82) |
| T-001 | P0 | REVIEW | data/ingestion/cli | ci-only | #2 | Data foundation: RPC client, models, SQLite store, ingestion engine, CLI |
| T-002 | P0 | REVIEW | data/providers | ci-only | #3 | DEX Screener, Jupiter, optional Birdeye adapters and cross-provider checks |
| T-003 | P0 | REVIEW | safety | ci-only | #4 | Discovery and deterministic safety screening |
| T-004 | P0 | REVIEW | features/strategies | ci-only | #5 | Point-in-time features, swap-level wallet flows, expiring signals |
| T-005 | P0 | REVIEW | risk | ci-only | #6 | Deterministic risk gate and persistent kill switch |
| T-007 | P0 | REVIEW | paper | ci-only | #8 | Paper broker and reconciling ledger |
| T-012 | P0 | REVIEW | tests | self | (this PR) | Property-based tests for trading arithmetic and state machines |
| T-013 | P0 | REVIEW | paper/backtest | self | (this PR) | Refuse entry fills below the signal's liquidity floor |
| T-014 | P0 | REVIEW | observability | self | (this PR) | Secret hygiene: stronger redaction and end-to-end leak test |
| T-033 | P0 | REVIEW | paper/risk/safety/ops | self | #16 | P0 audit corrections: fill-time quote freshness, marked-risk, Token-2022 fail-closed, paper-validation gate |
| T-023 | P1 | READY | paper/risk | none |  | Decide the failed-entry retry and cooldown policy |
| T-031 | P1 | READY | data/storage | none |  | Retention for provider_health, ingestion_runs and alerts |
| T-006 | P1 | REVIEW | backtest | ci-only | #7 | Backtester with conservative costs, walk-forward and locked holdout |
| T-008 | P1 | REVIEW | ops | ci-only | #9 | Operations: health check, alerts, reports, backups, secret scan, runbook |
| T-009 | P1 | REVIEW | safety/ops | ci-only | #10 | Token-2022 extension analysis and readiness gate |
| T-010 | P1 | REVIEW | safety/providers | ci-only | #11, #12 | Sell-route check (Jupiter quote) and wSOL/4xx health fix |
| T-032 | P1 | REVIEW | paper/backtest | self | #16 | Parity test: backtester and paper broker on the same tick path |
| T-035 | P1 | REVIEW | paper/risk | self | #16 | Reject entry fills whose price drifted beyond the approved entry price |
| T-015 | P1 | TESTING | ci | self | (this PR) | CI hardening: coverage gate, build smoke test, pip-audit, weekly deep properties |
| T-016 | P1 | TESTING | docs/process | self | (this PR) | Task register, development rules and status documents |
| T-024 | P2 | BACKLOG | backtest | none |  | Evaluate take-profit and trailing exits in the backtester (research only) |
| T-025 | P2 | BACKLOG | paper | none |  | Model partial fills in the execution model |
| T-028 | P2 | BACKLOG | cli | none |  | Split cli.py (about 1000 lines) by command group |
| T-026 | P2 | BLOCKED | providers/ai | none |  | Verify against live services that need keys (Birdeye parsing, Anthropic calls) |
| T-011 | P2 | REVIEW | ai | ci-only | #13 | Optional Claude Haiku advisor (veto-only) |
| T-027 | P3 | BACKLOG | safety | none |  | Research transaction simulation for honeypot detection (no signing) |
| T-029 | P3 | BACKLOG | process | none |  | Evaluate beads and sandcastle adoption triggers |
| T-017 | P3 | REVIEW | risk/safety/ingestion | self | (this PR) | Remove duplicated rule-result helpers and two type-ignores |
<!-- tasks:end -->
