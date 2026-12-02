"""Daily paper-validation evidence: one row per UTC day in which the PAPER pipeline really ran
(funded ledger, broker cycle, reconciliation) - as opposed to ingestion-only days.

Valuation policy (recorded on every row): open positions are marked at the newest non-future
DEX Screener price; a missing/stale mark is valued at cost and the cycle is counted in
`stale_mark_cycles` (so drawdown from such cycles is understated and is not trusted by the gate).
Drawdown is measured on marked equity against the running peak across all recorded days."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from autotrade.config import AppConfig
from autotrade.domain.timeutil import fmt_ts, parse_ts
from autotrade.paper import ledger
from autotrade.paper.broker import Event

VALUATION_POLICY = (
    "marked: newest non-future dexscreener price within {age}s; stale/missing at cost"
)


MIN_CYCLE_SPACING_SECONDS = 30  # faster repeats (manual loops) are not new evidence


def record_cycle(
    conn: sqlite3.Connection,
    now: datetime,
    config: AppConfig,
    events: Sequence[Event],
    problems: Sequence[str],
) -> None:
    if not conn.execute("SELECT 1 FROM ledger_entries WHERE kind='deposit'").fetchone():
        return  # unfunded ledger: nothing was paper-traded
    day = now.date().isoformat()
    equity, _, _ = ledger.equity(conn, now)
    stale = ledger.stale_marks(conn, now, config.risk.mark_max_age_seconds)
    prior = conn.execute(
        "SELECT peak_equity_usd, max_drawdown_marked FROM paper_validation_days "
        "WHERE day < ? ORDER BY day DESC LIMIT 1",
        (day,),
    ).fetchone()
    today = conn.execute("SELECT * FROM paper_validation_days WHERE day=?", (day,)).fetchone()
    if today is not None and (
        (now - parse_ts(today["last_cycle_at"])).total_seconds() < MIN_CYCLE_SPACING_SECONDS
    ):
        return
    peak = max(
        equity,
        Decimal(prior["peak_equity_usd"]) if prior else equity,
        Decimal(today["peak_equity_usd"]) if today else equity,
    )
    dd = (peak - equity) / peak if peak > 0 else Decimal(0)
    worst = max(
        dd,
        Decimal(today["max_drawdown_marked"]) if today else Decimal(0),
    )
    count = {k: sum(1 for e in events if e.outcome == k) for k in ("created", "filled")}
    count["failed"] = sum(1 for e in events if e.outcome == "failed")
    count["missed"] = sum(1 for e in events if e.outcome == "missed")
    ts = fmt_ts(now)
    conn.execute(
        "INSERT INTO paper_validation_days(day,cycles,reconciled_cycles,mismatches,"
        "stale_mark_cycles,orders_created,fills,failed,missed,first_cycle_at,last_cycle_at,"
        "end_equity_usd,peak_equity_usd,max_drawdown_marked,valuation_policy) "
        "VALUES (?,1,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(day) DO UPDATE SET "
        "cycles=cycles+1, reconciled_cycles=reconciled_cycles+excluded.reconciled_cycles, "
        "mismatches=mismatches+excluded.mismatches, "
        "stale_mark_cycles=stale_mark_cycles+excluded.stale_mark_cycles, "
        "orders_created=orders_created+excluded.orders_created, fills=fills+excluded.fills, "
        "failed=failed+excluded.failed, missed=missed+excluded.missed, "
        "last_cycle_at=excluded.last_cycle_at, end_equity_usd=excluded.end_equity_usd, "
        "peak_equity_usd=excluded.peak_equity_usd, "
        "max_drawdown_marked=excluded.max_drawdown_marked",
        (
            day,
            0 if problems else 1,
            len(problems),
            1 if stale else 0,
            count["created"],
            count["filled"],
            count["failed"],
            count["missed"],
            ts,
            ts,
            str(equity),
            str(peak),
            str(worst),
            VALUATION_POLICY.format(age=config.risk.mark_max_age_seconds),
        ),
    )
