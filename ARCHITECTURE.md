# Architecture (as built)

Design intent: [docs/MASTER_ARCHITECTURE.md](docs/MASTER_ARCHITECTURE.md). This file describes what exists.

```
providers (DexScreener, Jupiter, Birdeye?, Solana RPC read-only)
   -> ingestion (jobs, scheduler, freshness, cross-checks) -> SQLite (WAL, migrations 1-11)
   -> safety (m2-2 ruleset, Token-2022 extensions, sell route)
   -> features (point-in-time f1) -> strategies (hybrid-v1 signals, expiring)
   -> risk gate (deterministic; kill switch; optional AI veto)
   -> paper broker + append-only ledger (simulated fills only)
backtest: replays stored data through the same execution model (paper/execution_model.py)
ops: healthcheck, alerts, reports, backups, secret scan, readiness gate
```
Rules: strategy code cannot import execution; ingestion cannot import risk/paper; AI is optional and veto-only; money is `Decimal`; timestamps fixed-width UTC.
Layout: `src/autotrade/{domain,data,ingestion,safety,features,strategies,risk,paper,backtest,ops,ai,observability}`; CLI `autotrade` (`cli.py`).
Known gaps: no take-profit, no partial fills, no live-path parity test (no live path), backtest and broker parity untested (T-032).
