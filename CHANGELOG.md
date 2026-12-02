# Changelog

## Unreleased (eng-workflow-improvement)
- Fix (T-035): paper entries are refused when the fill price exceeds the risk-approved entry price by more than the slippage cap (migration 13, `paper_orders.entry_price_usd`).
- Test (T-032): backtester/paper-broker parity on the same tick path.
- P0 audit (see P0_AUDIT_REPORT.md): paper fills require a fresh, non-future, valid quote at execution time; stale exits hand over to the dead-token path.
- P0 audit: open-position marks must be fresh (`marks_fresh` rule, UNKNOWN => reject); stale marks never ratchet the drawdown peak.
- P0 audit: Token-2022 parsing is fail-closed (missing != empty, missing fields UNKNOWN, unrecognised rejects, fee bps validated); Token-2022 now disabled by default.
- P0 audit: readiness gate counts paper-validation days (new `paper_validation_days`, migration 12), not ingestion days; drawdown evidence is marked-to-market and labelled.
- Fix: kill switch now blocks fills of already-approved pending entries (paper broker); exits still run.
- Fix: daily loss stop uses worst of realized PnL and total equity change (open losses and failed-tx fees count).
- Fix: failed paper exits back off (`AUTOTRADE_PAPER_EXIT_RETRY_COOLDOWN_SECONDS`, default 60s) instead of paying a network fee every cycle (T-023, exits).
- Fix: risk slippage rule is now impact + `AUTOTRADE_RISK_SLIPPAGE_BUFFER` (default 0.005), matching the paper fill; sizing caps impact accordingly. Backtester aligned.
- Fix: backtester applies the equity-based daily loss stop and the drawdown halt.
- Chore: remove stray phone screenshots/photos from the repo root.
- Add: max-drawdown rule (`AUTOTRADE_RISK_MAX_DRAWDOWN`, default 0.10 from persisted peak equity); breach engages the halt; `kill-switch release` re-baselines the peak.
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
