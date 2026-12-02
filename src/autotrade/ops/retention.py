"""Bounded growth for operational tables. Audit data (decisions, evaluations, orders, fills,
ledger, equity, delivered alerts) is never deleted."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from autotrade.domain.timeutil import fmt_ts


def prune(conn: sqlite3.Connection, now: datetime, days: int) -> dict[str, int]:
    cutoff = fmt_ts(now - timedelta(days=days))
    out: dict[str, int] = {}
    # keep each provider's newest health row so "latest health" never disappears
    out["provider_health"] = conn.execute(
        "DELETE FROM provider_health WHERE checked_at < ? AND id NOT IN "
        "(SELECT MAX(id) FROM provider_health GROUP BY provider)",
        (cutoff,),
    ).rowcount
    out["ingestion_runs"] = conn.execute(
        "DELETE FROM ingestion_runs WHERE started_at < ? AND status != 'running'", (cutoff,)
    ).rowcount
    out["alerts"] = conn.execute(
        "DELETE FROM alerts WHERE ts < ? AND suppressed=1", (cutoff,)
    ).rowcount
    conn.commit()
    return out
