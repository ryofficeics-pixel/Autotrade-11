"""Persistent halt/kill switch. Survives restarts; only a human clears it."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from decimal import Decimal

from autotrade.domain.timeutil import fmt_ts

KEY = "halt"
PEAK_KEY = "peak_equity_usd"


def engage(conn: sqlite3.Connection, now: datetime, reason: str) -> None:
    conn.execute(
        "INSERT INTO risk_state(key,value,reason,updated_at) VALUES (?,?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, reason=excluded.reason, "
        "updated_at=excluded.updated_at",
        (KEY, "on", reason, fmt_ts(now)),
    )


def release(conn: sqlite3.Connection, now: datetime) -> None:
    """Human release. Also re-baselines the drawdown peak to the equity seen next."""
    conn.execute("DELETE FROM risk_state WHERE key=?", (PEAK_KEY,))
    conn.execute(
        "INSERT INTO risk_state(key,value,reason,updated_at) VALUES (?,?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, reason=excluded.reason, "
        "updated_at=excluded.updated_at",
        (KEY, "off", "released manually", fmt_ts(now)),
    )


def status(conn: sqlite3.Connection) -> tuple[bool, str | None]:
    """(halted, reason). No row = never engaged = running. Any other value halts (fail closed)."""
    row = conn.execute("SELECT value, reason FROM risk_state WHERE key=?", (KEY,)).fetchone()
    if row is None:
        return False, None
    return row["value"] != "off", row["reason"]


def update_peak(conn: sqlite3.Connection, now: datetime, equity: Decimal) -> Decimal:
    """Ratchet the persisted peak equity (USD) upward and return it."""
    row = conn.execute("SELECT value FROM risk_state WHERE key=?", (PEAK_KEY,)).fetchone()
    peak = max(Decimal(row["value"]), equity) if row else equity
    conn.execute(
        "INSERT INTO risk_state(key,value,reason,updated_at) VALUES (?,?,NULL,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (PEAK_KEY, str(peak), fmt_ts(now)),
    )
    return peak


def current_peak(conn: sqlite3.Connection, fallback: Decimal) -> Decimal:
    """Persisted peak without changing it (used while marks are unreliable)."""
    row = conn.execute("SELECT value FROM risk_state WHERE key=?", (PEAK_KEY,)).fetchone()
    return Decimal(row["value"]) if row else fallback
