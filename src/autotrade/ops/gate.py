"""Paper-to-live readiness report (docs/ACCEPTANCE_CRITERIA.md "Future live release gate").

It reports evidence; it NEVER enables anything. Live trading stays locked in code regardless of
the result, and item 10 (explicit user authorisation) is always NOT MET here."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from autotrade.config import AppConfig
from autotrade.ops.health import collect_issues

ZERO = Decimal(0)


class Gate(StrEnum):
    MET = "MET"
    NOT_MET = "NOT_MET"
    UNKNOWN = "UNKNOWN"  # needs data or a value only you can provide
    MANUAL = "MANUAL"  # cannot be automated; needs a human/independent review


@dataclass(frozen=True)
class Item:
    name: str
    status: Gate
    evidence: str
    evidence_item: bool = True  # False: human review / authorisation, never automatable


def consecutive_days(conn: sqlite3.Connection, today: date) -> int:
    """Trailing run of UTC days with at least one successful ingestion run (today may be
    incomplete, so a missing today is tolerated; any other missing day ends the run)."""
    days = {
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT substr(started_at,1,10) FROM ingestion_runs "
            "WHERE status IN ('success','partial')"
        )
    }
    cursor = today if today.isoformat() in days else today - timedelta(days=1)
    n = 0
    while cursor.isoformat() in days:
        n += 1
        cursor -= timedelta(days=1)
    return n


def validation_days(conn: sqlite3.Connection, today: date, min_cycles: int) -> int:
    """Trailing run of UTC days of real PAPER validation: at least `min_cycles` broker+reconcile
    cycles, every cycle reconciled, zero mismatches. Ingestion-only days never count. Today may be
    incomplete, so a missing today is tolerated; any other missing day ends the run."""
    days = {
        r[0]
        for r in conn.execute(
            "SELECT day FROM paper_validation_days WHERE cycles >= ? AND mismatches = 0 "
            "AND reconciled_cycles = cycles",
            (min_cycles,),
        )
    }
    cursor = today if today.isoformat() in days else today - timedelta(days=1)
    n = 0
    while cursor.isoformat() in days:
        n += 1
        cursor -= timedelta(days=1)
    return n


def marked_drawdown(conn: sqlite3.Connection) -> tuple[Decimal, int] | None:
    """(worst marked-to-market drawdown over all recorded paper days, cycles that had stale or
    missing marks). None when no paper day was recorded."""
    rows = conn.execute(
        "SELECT max_drawdown_marked, stale_mark_cycles FROM paper_validation_days"
    ).fetchall()
    if not rows:
        return None
    return (
        max(Decimal(r["max_drawdown_marked"]) for r in rows),
        sum(int(r["stale_mark_cycles"]) for r in rows),
    )


def trade_returns(conn: sqlite3.Connection) -> list[Decimal]:
    return [
        Decimal(r["realized_pnl_usd"]) / Decimal(r["cost_basis_usd"])
        for r in conn.execute(
            "SELECT realized_pnl_usd, cost_basis_usd FROM paper_positions "
            "WHERE closed_at IS NOT NULL ORDER BY closed_at"
        )
    ]


def lower_bound(returns: list[Decimal], z: Decimal) -> tuple[Decimal, Decimal] | None:
    """(mean, one-sided lower confidence bound of the mean). Normal approximation; needs n>=2."""
    n = len(returns)
    if n < 2:
        return None
    mean = sum(returns, ZERO) / n
    var = sum(((r - mean) ** 2 for r in returns), ZERO) / (n - 1)
    se = (var / n).sqrt()
    return mean, mean - z * se


def realized_max_drawdown(conn: sqlite3.Connection) -> Decimal | None:
    dep = conn.execute("SELECT amount_usd FROM ledger_entries WHERE kind='deposit'").fetchone()
    if dep is None:
        return None
    equity = Decimal(dep["amount_usd"])
    events = [
        (r["closed_at"], Decimal(r["realized_pnl_usd"]))
        for r in conn.execute(
            "SELECT closed_at, realized_pnl_usd FROM paper_positions WHERE closed_at IS NOT NULL"
        )
    ] + [
        (r["ts"], Decimal(r["amount_usd"]))
        for r in conn.execute(
            "SELECT ts, amount_usd FROM ledger_entries WHERE kind='failed_tx_fee'"
        )
    ]
    peak, worst = equity, ZERO
    for _, pnl in sorted(events):
        equity += pnl
        peak = max(peak, equity)
        worst = max(worst, (peak - equity) / peak if peak > 0 else ZERO)
    return worst


def evaluate(conn: sqlite3.Connection, now: datetime, config: AppConfig) -> list[Item]:
    g = config.gate
    items: list[Item] = []

    def add(name: str, status: Gate, evidence: str, evidence_item: bool = True) -> None:
        items.append(Item(name, status, evidence, evidence_item))

    days = validation_days(conn, now.date(), g.min_daily_cycles)
    ingest_days = consecutive_days(conn, now.date())
    add(
        f"{g.min_days} consecutive paper-validation days",
        Gate.MET if days >= g.min_days else Gate.NOT_MET,
        f"{days} consecutive UTC day(s) with >= {g.min_daily_cycles} reconciled paper cycles and "
        f"zero mismatches (ingestion-only days do not count: {ingest_days} ingestion day(s))",
    )

    mism = conn.execute(
        "SELECT COUNT(*) n FROM alerts WHERE key='ledger_mismatch' AND suppressed=0"
    ).fetchone()["n"]
    mism += conn.execute(
        "SELECT COALESCE(SUM(mismatches),0) n FROM paper_validation_days"
    ).fetchone()["n"]
    funded = conn.execute("SELECT 1 FROM ledger_entries WHERE kind='deposit'").fetchone()
    add(
        "zero ledger mismatches",
        Gate.MET if funded and mism == 0 else (Gate.NOT_MET if mism else Gate.UNKNOWN),
        f"{mism} ledger-mismatch alert(s) recorded" if funded else "paper ledger not funded",
    )

    rets = trade_returns(conn)
    add(
        f"minimum sample ({g.min_trades} closed paper trades)",
        Gate.MET if len(rets) >= g.min_trades else Gate.NOT_MET,
        f"{len(rets)} closed trades",
    )

    lb = lower_bound(rets, g.confidence_z)
    if lb is None or len(rets) < g.min_trades:
        add(
            "positive net expectancy (paper, after costs)",
            Gate.UNKNOWN,
            "not enough closed trades for the pre-registered test",
        )
    else:
        mean, low = lb
        add(
            "positive net expectancy (paper, after costs)",
            Gate.MET if low > 0 else Gate.NOT_MET,
            f"mean {mean:.4f} per trade, lower bound {low:.4f} (z={g.confidence_z})",
        )

    hold = conn.execute(
        "SELECT summary, contaminated FROM experiments "
        "WHERE kind='holdout' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if hold is None:
        add("positive expectancy on the untouched holdout", Gate.UNKNOWN, "no holdout run recorded")
    else:
        s = json.loads(hold["summary"])
        exp = s.get("expectancy_return_per_trade")
        n = int(s.get("trades", 0))
        if hold["contaminated"]:
            add(
                "positive expectancy on the untouched holdout",
                Gate.NOT_MET,
                "holdout is CONTAMINATED (evaluated under more than one configuration)",
            )
        elif exp is None or n < g.min_holdout_trades:
            add(
                "positive expectancy on the untouched holdout",
                Gate.UNKNOWN,
                f"{n} holdout trades (< {g.min_holdout_trades})",
            )
        else:
            add(
                "positive expectancy on the untouched holdout",
                Gate.MET if Decimal(exp) > 0 else Gate.NOT_MET,
                f"expectancy {exp} per trade over {n} trades",
            )

    name = "marked-to-market drawdown within approved budget"
    marked = marked_drawdown(conn)
    realized = realized_max_drawdown(conn)
    realized_txt = (
        ""
        if realized is None
        else f"; realized-only drawdown (EXCLUDES open-position losses) {realized:.4f}"
    )
    if g.max_drawdown_fraction is None:
        add(name, Gate.UNKNOWN, "no approved budget set (AUTOTRADE_GATE_MAX_DRAWDOWN)")
    elif marked is None:
        add(name, Gate.UNKNOWN, "no paper-validation days recorded" + realized_txt)
    elif marked[1] > 0:
        add(
            name,
            Gate.UNKNOWN,
            f"{marked[1]} cycle(s) had stale/missing marks: marked drawdown {marked[0]:.4f} is "
            "understated and not trusted" + realized_txt,
        )
    else:
        add(
            name,
            Gate.MET if marked[0] <= g.max_drawdown_fraction else Gate.NOT_MET,
            f"marked-to-market max drawdown {marked[0]:.4f} vs budget {g.max_drawdown_fraction} "
            "(policy: newest fresh dexscreener mark, running peak across paper days)"
            + realized_txt,
        )

    critical = [i for i in collect_issues(conn, now, config) if i.severity == "critical"]
    add(
        "no unresolved critical operational/reconciliation issue",
        Gate.MET if not critical else Gate.NOT_MET,
        "none" if not critical else "; ".join(f"{i.key}" for i in critical),
    )

    add(
        "signer and transaction integration independently reviewed",
        Gate.MANUAL,
        "no signer or transaction code exists in this repository (by design)",
        False,
    )
    add(
        "fee and loss budget explicitly approved",
        Gate.UNKNOWN if g.approved_loss_budget_usd is None else Gate.MET,
        "set AUTOTRADE_GATE_LOSS_BUDGET_USD to record your approval"
        if g.approved_loss_budget_usd is None
        else f"approved loss budget {g.approved_loss_budget_usd} USD",
    )
    add(
        "explicit user authorisation of live mode",
        Gate.NOT_MET,
        "live mode is locked in code; enabling it requires a separate reviewed change",
        False,
    )
    return items
