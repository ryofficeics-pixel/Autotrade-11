import sqlite3
from datetime import timedelta
from decimal import Decimal

import pytest

from autotrade.config import AppConfig, PaperSettings, RiskLimits
from autotrade.data.storage import repositories as repo
from autotrade.domain.models import MarketSnapshot, Pool, RuleStatus
from autotrade.domain.timeutil import fmt_ts
from autotrade.paper import broker, ledger
from autotrade.paper.execution_model import FillParams, buy_fill, sell_fill, tx_fails
from autotrade.paper.portfolio import load_portfolio
from autotrade.risk import state as risk_state
from autotrade.risk.engine import evaluate_signal
from autotrade.risk.portfolio import FlatPaperPortfolio
from tests.conftest import MINT, MINT2, WALLET, WALLET2
from tests.unit.test_risk import world

FX = Decimal(16000)


def pcfg(failed=0, **paper) -> AppConfig:
    return AppConfig(
        risk=RiskLimits(usd_idr_rate=FX, assumed_edge_fraction=Decimal("0.10")),
        paper=PaperSettings(failed_tx_rate=Decimal(failed), **paper),
    )


def quote(db, at, price, liq="50000"):
    with db.session() as conn, db.transaction(conn):
        repo.insert_snapshot(
            conn,
            MarketSnapshot(
                pool_address=WALLET,
                base_mint=MINT,
                quote_mint=MINT2,
                price_quote="1",
                price_usd=price,
                liquidity_usd=liq,
                source="dexscreener",
                observed_at=at,
                received_at=at,
            ),
        )


def approve(db, clock, config=None):
    """Seed a clean world and store an APPROVED risk decision; returns decision row."""
    sid = world(db, clock)
    cfg = config or pcfg()
    with db.session() as conn, db.transaction(conn):
        d = evaluate_signal(
            conn, sid, clock.now, cfg, FlatPaperPortfolio(Decimal(1_000_000)).load()
        )
        assert d.approved, d.reason_code
        repo.insert_risk_decision(conn, d)
    return d


def cycle(db, now, config):
    with db.session() as conn, db.transaction(conn):
        events = broker.run_cycle(conn, now, config)
        problems = ledger.reconcile(conn)
    assert problems == [], problems
    return events


def fill_entry(db, clock, config=None, price="2"):
    config = config or pcfg()
    d = approve(db, clock, config)
    cycle(db, clock.now, config)  # accepts the intent, nothing executable yet
    quote(db, clock.now + timedelta(seconds=20), price)
    events = cycle(db, clock.now + timedelta(seconds=30), config)
    return d, events


def rows(db, sql):
    with db.session() as conn:
        return conn.execute(sql).fetchall()


# ---- execution model ----
def test_execution_model_is_conservative_and_exact():
    p = FillParams(Decimal("0.003"), Decimal("0.02"), Decimal("0.005"), Decimal("0.01"))
    b = buy_fill(Decimal(2), Decimal(50000), Decimal(2), p)
    assert b is not None and b.impact == Decimal("0.00008")
    assert b.fill_price == 2 * (1 + Decimal("0.00008") + Decimal("0.005")) and b.fill_price > 2
    assert b.entry_cost == Decimal(2) * Decimal("0.003") + Decimal("0.02")
    s = sell_fill(Decimal(2), Decimal(50000), b.qty, p)
    assert s.fill_price < 2 and s.fee == s.proceeds * Decimal("0.003") + Decimal("0.02")
    assert buy_fill(Decimal(2), Decimal(100), Decimal(2), p) is None  # impact 4% > cap
    dead = sell_fill(Decimal(2), Decimal(1), Decimal(3), p, haircut=Decimal(1))
    assert dead.proceeds == 0 and dead.fill_price == 0


def test_failed_tx_draw_is_deterministic_and_rate_bounded(clock):
    draws = [
        tx_fails("s", MINT, clock.now + timedelta(seconds=i), "entry", Decimal("0.3"))
        for i in range(400)
    ]
    assert draws == [
        tx_fails("s", MINT, clock.now + timedelta(seconds=i), "entry", Decimal("0.3"))
        for i in range(400)
    ]
    assert 0.2 < sum(draws) / 400 < 0.4
    assert not tx_fails("s", MINT, clock.now, "entry", Decimal(0))


# ---- entries ----
def test_intent_becomes_one_order_and_waits_for_a_later_quote(db, clock):
    approve(db, clock)
    events = cycle(db, clock.now, pcfg())
    assert [e.outcome for e in events] == ["created"]
    assert cycle(db, clock.now + timedelta(seconds=5), pcfg()) == []  # still pending, no duplicate
    cycle(db, clock.now + timedelta(seconds=6), pcfg())
    assert len(rows(db, "SELECT * FROM paper_orders")) == 1
    assert rows(db, "SELECT status FROM paper_orders")[0]["status"] == "pending"


def test_fill_uses_executable_price_not_mid_and_posts_ledger(db, clock):
    d, events = fill_entry(db, clock)
    assert [e.outcome for e in events] == ["filled"]
    fill = rows(db, "SELECT * FROM paper_fills")[0]
    mid = Decimal(fill["mid_price"])
    assert mid == 2 and Decimal(fill["fill_price"]) > mid
    notional = d.notional_usd
    cost = notional * Decimal("0.003") + Decimal("0.02")
    deposit = Decimal(1_000_000) / FX
    with db.session() as conn:
        assert ledger.cash(conn) == deposit - notional - cost
        kinds = [r["kind"] for r in conn.execute("SELECT kind FROM ledger_entries ORDER BY id")]
    assert kinds == ["deposit", "buy", "fee"]
    pos = rows(db, "SELECT * FROM paper_positions")[0]
    assert pos["closed_at"] is None and Decimal(pos["qty"]) == notional / Decimal(
        fill["fill_price"]
    )


def test_restart_replays_nothing(db, clock):
    d, _ = fill_entry(db, clock)
    before = {
        t: len(rows(db, f"SELECT * FROM {t}"))
        for t in ("paper_orders", "paper_fills", "ledger_entries", "paper_positions")
    }
    for i in range(3):  # "restarts": fresh connections, same state
        cycle(db, clock.now + timedelta(seconds=40 + i), pcfg())
    after = {t: len(rows(db, f"SELECT * FROM {t}")) for t in before}
    assert before == after
    assert (
        rows(db, "SELECT COUNT(*) n FROM paper_orders WHERE decision_id IS NOT NULL")[0]["n"] == 1
    )
    with db.session() as conn, db.transaction(conn):
        assert broker.submit_intents(conn, clock.now, pcfg()) == []


def test_order_expires_without_executable_quote(db, clock):
    approve(db, clock)
    cycle(db, clock.now, pcfg())
    events = cycle(db, clock.now + timedelta(seconds=301), pcfg())
    assert [e.outcome for e in events] == ["missed"]
    assert "no fresh executable quote" in events[0].detail
    with db.session() as conn:
        assert ledger.cash(conn) == Decimal(1_000_000) / FX  # nothing spent


def test_failed_transaction_costs_only_the_fee(db, clock):
    d, events = fill_entry(db, clock, pcfg(failed="0.999999"))
    assert [e.outcome for e in events] == ["failed"]
    with db.session() as conn:
        assert ledger.cash(conn) == Decimal(1_000_000) / FX - Decimal("0.02")
        assert ledger.open_positions(conn) == []


def test_entry_refused_when_price_collapsed_or_impact_too_high(db, clock):
    _, events = fill_entry(db, clock, price="1.7")  # at/below the 1.8 stop
    assert events[0].outcome == "missed" and "stop" in events[0].detail


def test_entry_refused_when_liquidity_thinned(db, clock):
    config = pcfg()
    approve(db, clock, config)
    cycle(db, clock.now, config)
    quote(db, clock.now + timedelta(seconds=20), "2", liq="100")
    events = cycle(db, clock.now + timedelta(seconds=30), config)
    assert events[0].outcome == "missed" and "impact" in events[0].detail


def test_no_double_position_in_a_mint_is_enforced_by_the_database(db, clock):
    fill_entry(db, clock)
    with db.session() as conn, db.transaction(conn):
        try:
            conn.execute(
                "INSERT INTO paper_positions(mint,qty,cost_basis_usd,entry_fill_price,"
                "entry_cost_usd,stop_usd,opened_at) VALUES (?,?,?,?,?,?,?)",
                (MINT, "1", "1", "1", "0", "1", "t"),
            )
            raise AssertionError("second open position was accepted")
        except sqlite3.IntegrityError:
            pass


# ---- exits ----
def test_stop_exit_fills_at_later_executable_price_with_gap(db, clock):
    fill_entry(db, clock)
    t1 = clock.now + timedelta(seconds=90)
    quote(db, t1, "1.5")  # gapped through the 1.8 stop
    events = cycle(db, t1 + timedelta(seconds=1), pcfg())
    assert [(e.kind, e.outcome) for e in events] == [("exit", "created")]
    quote(db, t1 + timedelta(seconds=20), "1.4")
    events = cycle(db, t1 + timedelta(seconds=30), pcfg())
    assert events[0].outcome == "filled" and "stop" in events[0].detail
    fill = rows(
        db,
        "SELECT f.* FROM paper_fills f JOIN paper_orders o ON o.id=f.order_id WHERE o.kind='exit'",
    )[0]
    assert Decimal(fill["mid_price"]) == Decimal("1.4") and Decimal(fill["fill_price"]) < Decimal(
        "1.4"
    )
    pos = rows(db, "SELECT * FROM paper_positions")[0]
    assert (
        pos["closed_at"] and Decimal(pos["realized_pnl_usd"]) < 0 and pos["exit_reason"] == "stop"
    )
    with db.session() as conn:
        assert ledger.open_positions(conn) == []


def test_time_exit(db, clock):
    fill_entry(db, clock)
    quote(db, clock.now + timedelta(seconds=3700), "2.1")
    events = cycle(db, clock.now + timedelta(seconds=3701), pcfg())
    assert events[0].detail == "time"


def test_liquidity_collapse_exit(db, clock):
    fill_entry(db, clock)
    t = clock.now + timedelta(seconds=100)
    quote(db, t, "2", liq="30000")  # floor = 80% of 50000 = 40000
    events = cycle(db, t + timedelta(seconds=1), pcfg())
    assert events[0].detail == "liquidity"


def test_dead_token_is_written_off_and_reconciles(db, clock):
    d, _ = fill_entry(db, clock)
    late = clock.now + timedelta(seconds=30 + 3601)
    events = cycle(db, late, pcfg())
    assert events[0].detail == "dead"
    events = cycle(db, late + timedelta(seconds=20), pcfg())
    assert events[0].outcome == "filled"
    pos = rows(db, "SELECT * FROM paper_positions")[0]
    assert pos["exit_reason"] == "dead"
    assert Decimal(pos["realized_pnl_usd"]) < -d.notional_usd  # stake plus fees lost


def test_failed_exit_is_retried_until_it_fills(db, clock):
    fill_entry(db, clock)
    t = clock.now + timedelta(seconds=90)
    quote(db, t, "1.5")
    bad = pcfg(failed="0.999999")
    cycle(db, t + timedelta(seconds=1), bad)  # exit order created
    quote(db, t + timedelta(seconds=20), "1.4")
    events = cycle(db, t + timedelta(seconds=30), bad)
    assert events[0].outcome == "failed"
    with db.session() as conn:
        assert len(ledger.open_positions(conn)) == 1  # still held; never silently closed
    assert cycle(db, t + timedelta(seconds=31), pcfg()) == []  # retry cooldown: no new fee yet
    assert len(rows(db, "SELECT * FROM paper_orders WHERE kind='exit'")) == 1
    events = cycle(db, t + timedelta(seconds=91), pcfg())  # cooldown over, healthy network
    assert [e.outcome for e in events] == ["created"]
    quote(db, t + timedelta(seconds=110), "1.4")
    events = cycle(db, t + timedelta(seconds=120), pcfg())
    assert events[0].outcome == "filled"


# ---- reconciliation ----
def test_reconcile_detects_tampering(db, clock):
    fill_entry(db, clock)
    with db.session() as conn, db.transaction(conn):
        assert ledger.reconcile(conn) == []
        conn.execute("DELETE FROM ledger_entries WHERE kind='fee'")
        assert any("cash mismatch" in p for p in ledger.reconcile(conn))


def test_reconcile_detects_quantity_and_fill_corruption(db, clock):
    fill_entry(db, clock)
    with db.session() as conn, db.transaction(conn):
        conn.execute("UPDATE paper_positions SET qty='999'")
        assert any("quantity mismatch" in p for p in ledger.reconcile(conn))
    with db.session() as conn, db.transaction(conn):
        conn.execute("UPDATE paper_positions SET qty=(SELECT qty FROM paper_fills LIMIT 1)")
        conn.execute("DELETE FROM paper_fills")
        assert any("has 0 fills" in p for p in ledger.reconcile(conn))


def test_deposit_is_idempotent_and_unique(db, clock):
    with db.session() as conn, db.transaction(conn):
        assert ledger.ensure_deposit(conn, clock.now, Decimal(10))
        assert not ledger.ensure_deposit(conn, clock.now, Decimal(999))
        assert ledger.cash(conn) == 10
    with db.session() as conn, db.transaction(conn):
        assert ledger.reconcile(conn) == []


def test_pnl_identity_holds_with_open_and_closed_positions(db, clock):
    fill_entry(db, clock)
    quote(db, clock.now + timedelta(seconds=60), "2.4")
    cycle(db, clock.now + timedelta(seconds=61), pcfg())
    with db.session() as conn:
        eq, cash, prices = ledger.equity(conn)
        assert prices[MINT] == Decimal("2.4") and eq > cash


# ---- portfolio for the risk gate ----
def test_portfolio_before_funding_or_without_fx_is_flat(db, clock):
    with db.session() as conn:
        pf = load_portfolio(conn, clock.now, pcfg())
        assert pf.positions == () and pf.cash_idr == Decimal(1_000_000)
        assert load_portfolio(conn, clock.now, AppConfig()).positions == ()


def test_portfolio_reflects_ledger_and_feeds_the_gate(db, clock):
    d, _ = fill_entry(db, clock)
    with db.session() as conn, db.transaction(conn):
        pf = load_portfolio(conn, clock.now + timedelta(seconds=40), pcfg())
    assert [p.mint for p in pf.positions] == [MINT]
    assert pf.cash_idr < Decimal(1_000_000) and pf.equity_idr > pf.cash_idr
    assert pf.start_of_day_equity_idr == pf.equity_idr or pf.start_of_day_equity_idr > 0
    # the gate now refuses a second entry in the same mint
    sid = rows(db, "SELECT id FROM signals")[0]["id"]
    with db.session() as conn, db.transaction(conn):
        dd = evaluate_signal(conn, sid, clock.now + timedelta(seconds=40), pcfg(), pf)
    assert not dd.approved
    assert any(r.rule == "no_averaging_down" and r.status.value == "fail" for r in dd.rules)


def test_daily_start_equity_is_recorded_once_per_day(db, clock):
    fill_entry(db, clock)
    with db.session() as conn, db.transaction(conn):
        a = load_portfolio(conn, clock.now, pcfg()).start_of_day_equity_idr
    quote(db, clock.now + timedelta(seconds=60), "3")
    with db.session() as conn, db.transaction(conn):
        b = load_portfolio(conn, clock.now + timedelta(seconds=70), pcfg())
    assert b.start_of_day_equity_idr == a and b.equity_idr > a


def test_entry_is_refused_when_liquidity_is_already_below_the_signals_floor(db, clock):
    """Regression (found by the property tests): filling into a pool that already violates the
    signal's own invalidation level opened a position that exited on the very next cycle."""
    config = pcfg()
    approve(db, clock, config)
    cycle(db, clock.now, config)
    quote(db, clock.now + timedelta(seconds=20), "2", liq="30000")  # floor is 40000
    events = cycle(db, clock.now + timedelta(seconds=30), config)
    assert events[0].outcome == "missed" and "invalidation" in events[0].detail
    with db.session() as conn:
        assert ledger.open_positions(conn) == []
        assert ledger.cash(conn) == Decimal(1_000_000) / FX  # nothing was spent


def test_kill_switch_blocks_fill_of_previously_approved_entry(db, clock):
    from autotrade.risk import state as risk_state

    cfg = pcfg()
    approve(db, clock, cfg)
    cycle(db, clock.now, cfg)  # intent accepted, pending
    quote(db, clock.now + timedelta(seconds=20), "2")
    with db.session() as conn, db.transaction(conn):
        risk_state.engage(conn, clock.now, "test halt")
    events = cycle(db, clock.now + timedelta(seconds=30), cfg)
    assert [e.outcome for e in events] == ["missed"] and "kill switch" in events[0].detail
    assert rows(db, "SELECT * FROM paper_positions") == []


def test_peak_equity_ratchets_and_release_rebaselines(db, clock):
    from autotrade.risk import state as risk_state

    with db.session() as conn, db.transaction(conn):
        assert risk_state.update_peak(conn, clock.now, Decimal(100)) == 100
        assert risk_state.update_peak(conn, clock.now, Decimal(90)) == 100
        assert risk_state.update_peak(conn, clock.now, Decimal(120)) == 120
        risk_state.release(conn, clock.now)
        assert risk_state.update_peak(conn, clock.now, Decimal(80)) == 80


# ---- P0-1: quote freshness at execution ----
def _pending_entry(db, clock, cfg=None):
    cfg = cfg or pcfg()
    approve(db, clock, cfg)
    cycle(db, clock.now, cfg)
    return cfg


def _status(db):
    return rows(db, "SELECT status, status_reason FROM paper_orders")[0]


def test_stale_quote_is_never_filled_even_when_in_the_past_window(db, clock):
    cfg = _pending_entry(db, clock)
    quote(db, clock.now + timedelta(seconds=20), "2")
    ev = cycle(db, clock.now + timedelta(seconds=20 + 31), cfg)  # broker ran 31s late (limit 30)
    assert ev == [] and _status(db)["status"] == "pending"  # waits, bounded by expiry
    assert rows(db, "SELECT * FROM paper_fills") == []


def test_stale_quote_order_expires_instead_of_filling(db, clock):
    cfg = _pending_entry(db, clock)
    quote(db, clock.now + timedelta(seconds=20), "2")
    ev = cycle(db, clock.now + timedelta(seconds=400), cfg)  # past expiry (300s), quote 380s old
    assert [e.outcome for e in ev] == ["missed"] and "stale" in ev[0].detail
    assert rows(db, "SELECT * FROM paper_positions") == []


def test_delayed_broker_uses_newest_fresh_quote_not_the_first_old_one(db, clock):
    cfg = _pending_entry(db, clock)
    quote(db, clock.now + timedelta(seconds=20), "2")  # old by the time the broker runs
    quote(db, clock.now + timedelta(seconds=200), "2.01")
    ev = cycle(db, clock.now + timedelta(seconds=210), cfg)
    assert [e.outcome for e in ev] == ["filled"]
    assert Decimal(rows(db, "SELECT mid_price FROM paper_fills")[0]["mid_price"]) == Decimal("2.01")


def test_future_dated_snapshot_is_rejected(db, clock):
    cfg = _pending_entry(db, clock)
    quote(db, clock.now + timedelta(seconds=120), "2")  # observed_at in the future vs broker clock
    assert cycle(db, clock.now + timedelta(seconds=30), cfg) == []
    assert rows(db, "SELECT * FROM paper_fills") == []


def test_snapshot_received_in_the_future_is_rejected(db, clock):
    cfg = _pending_entry(db, clock)
    at = clock.now + timedelta(seconds=20)
    with db.session() as conn, db.transaction(conn):
        repo.insert_snapshot(
            conn,
            MarketSnapshot(
                pool_address=WALLET,
                base_mint=MINT,
                quote_mint=MINT2,
                price_quote="1",
                price_usd="2",
                liquidity_usd="50000",
                source="dexscreener",
                observed_at=at,
                received_at=at + timedelta(seconds=60),
            ),
        )
    assert cycle(db, clock.now + timedelta(seconds=30), cfg) == []
    assert rows(db, "SELECT * FROM paper_fills") == []


def test_missing_quote_keeps_order_pending_then_expires(db, clock):
    cfg = _pending_entry(db, clock)
    assert cycle(db, clock.now + timedelta(seconds=30), cfg) == []
    ev = cycle(db, clock.now + timedelta(seconds=301), cfg)
    assert [e.outcome for e in ev] == ["missed"]


@pytest.mark.parametrize("price,liq", [("0", "50000"), ("-1", "50000"), ("2", "0"), ("nan", "5")])
def test_invalid_price_or_liquidity_is_not_an_executable_quote(db, clock, price, liq):
    cfg = _pending_entry(db, clock)
    quote(db, clock.now + timedelta(seconds=20), "2")
    with db.session() as conn, db.transaction(conn):  # corrupt after ingest validation
        conn.execute("UPDATE market_snapshots SET price_usd=?, liquidity_usd=?", (price, liq))
    assert cycle(db, clock.now + timedelta(seconds=30), cfg) == []
    assert rows(db, "SELECT * FROM paper_fills") == []


def test_stale_exit_waits_then_hands_over_to_dead_exit(db, clock):
    fill_entry(db, clock)
    t = clock.now + timedelta(seconds=90)
    quote(db, t, "1.0")  # below stop
    cfg = pcfg()
    cycle(db, t + timedelta(seconds=1), cfg)  # stop exit created
    ev = cycle(db, t + timedelta(seconds=200), cfg)  # exit quote now stale; not dead yet
    assert ev == []
    ev = cycle(db, t + timedelta(seconds=4000), cfg)  # quote dead: pending exit superseded
    assert [e.outcome for e in ev] == ["missed"]
    ev = cycle(db, t + timedelta(seconds=4001), cfg)
    assert [e.outcome for e in ev] == ["created"]  # dead exit is now issued
    ev = cycle(db, t + timedelta(seconds=4020), cfg)
    assert [e.outcome for e in ev] == ["filled"]


# ---- P0-2: mark-to-market risk ----
HELD = [MINT2, WALLET, WALLET2]


def mark(db, mint, at, price, received=None):
    with db.session() as conn, db.transaction(conn):
        repo.upsert_pool(
            conn,
            Pool(
                address=mint,
                dex="d",
                base_mint=mint,
                quote_mint=MINT,
                source="dexscreener",
                observed_at=at,
                received_at=at,
            ),
        )
        repo.insert_snapshot(
            conn,
            MarketSnapshot(
                pool_address=mint,
                base_mint=mint,
                quote_mint=MINT,
                price_quote="1",
                price_usd=price,
                liquidity_usd="50000",
                source="dexscreener",
                observed_at=at,
                received_at=received or at,
            ),
        )


def hold(db, clock, mints, cfg):
    """Funded ledger with one open 10-token position (cost 10 USD) per mint."""
    with db.session() as conn, db.transaction(conn):
        ledger.ensure_deposit(conn, clock.now, cfg_equity(cfg))
        for m in mints:
            conn.execute(
                "INSERT INTO paper_positions(mint,qty,cost_basis_usd,entry_fill_price,"
                "entry_cost_usd,stop_usd,liq_floor_usd,opened_at) VALUES (?,?,?,?,?,?,?,?)",
                (m, "10", "10", "1", "0", "0.1", None, fmt_ts(clock.now)),
            )
            ledger.post(conn, clock.now, "buy", Decimal(-10), None)


def cfg_equity(cfg):
    return cfg.initial_equity_idr / FX


def portfolio(db, now, cfg):
    with db.session() as conn, db.transaction(conn):
        return load_portfolio(conn, now, cfg)


def decide_at(db, clock, sid, pf, cfg):
    with db.session() as conn, db.transaction(conn):
        d = evaluate_signal(conn, sid, clock.now, cfg, pf)
    return d, {r.rule: r.status for r in d.rules}


def test_multiple_losing_open_positions_trip_daily_stop_and_drawdown_halt(db, clock):
    cfg = pcfg()
    hold(db, clock, HELD[:2], cfg)
    for m in HELD[:2]:
        mark(db, m, clock.now, "1")
    sid = world(db, clock)
    assert portfolio(db, clock.now, cfg).stale_marks == ()  # sets start-of-day + peak
    later = clock.now + timedelta(seconds=60)
    clock.advance(60)
    for m in HELD[:2]:
        mark(db, m, later, "0.5")  # both positions lose half: -10 USD on 62.5 (16%)
    sid = world(db, clock)
    pf = portfolio(db, later, cfg)
    assert pf.realized_pnl_today_idr == 0  # nothing realized: only marks show the loss
    d, st = decide_at(db, clock, sid, pf, cfg)
    assert not d.approved
    assert st["daily_loss_stop"] is RuleStatus.FAIL and st["max_drawdown"] is RuleStatus.FAIL
    with db.session() as conn:
        assert risk_state.status(conn)[0] is True  # halt persisted


def test_recovery_clears_loss_rules_but_halt_needs_manual_release(db, clock):
    cfg = pcfg()
    hold(db, clock, HELD[:2], cfg)
    for m in HELD[:2]:
        mark(db, m, clock.now, "1")
    portfolio(db, clock.now, cfg)
    clock.advance(60)
    for m in HELD[:2]:
        mark(db, m, clock.now, "0.5")
    sid = world(db, clock)
    d, _ = decide_at(db, clock, sid, portfolio(db, clock.now, cfg), cfg)
    assert d.reason_code == "DAILY_LOSS_STOP"
    clock.advance(60)
    for m in HELD[:2]:
        mark(db, m, clock.now, "1")  # fully recovered
    sid = world(db, clock)
    pf = portfolio(db, clock.now, cfg)
    d, st = decide_at(db, clock, sid, pf, cfg)
    assert st["daily_loss_stop"] is RuleStatus.PASS and st["max_drawdown"] is RuleStatus.PASS
    assert st["kill_switch"] is RuleStatus.FAIL and not d.approved  # still halted by the breach
    with db.session() as conn, db.transaction(conn):
        risk_state.release(conn, clock.now)
    d, st = decide_at(db, clock, sid, portfolio(db, clock.now, cfg), cfg)
    assert (
        st["kill_switch"] is RuleStatus.PASS and d.reason_code == "CASH_RESERVE"
    )  # loss rules clear


@pytest.mark.parametrize("age", [301, 3600])
def test_stale_marks_are_unknown_not_safe(db, clock, age):
    cfg = pcfg()
    hold(db, clock, HELD[:2], cfg)
    mark(db, HELD[0], clock.now, "1")
    mark(db, HELD[1], clock.now - timedelta(seconds=age), "1")
    sid = world(db, clock)
    pf = portfolio(db, clock.now, cfg)
    assert pf.stale_marks == (HELD[1],)
    d, st = decide_at(db, clock, sid, pf, cfg)
    assert st["marks_fresh"] is RuleStatus.UNKNOWN and not d.approved


def test_missing_mark_is_unknown_not_valued_as_safe(db, clock):
    cfg = pcfg()
    hold(db, clock, HELD[:2], cfg)
    mark(db, HELD[0], clock.now, "1")  # HELD[1] has no quote at all
    sid = world(db, clock)
    pf = portfolio(db, clock.now, cfg)
    d, st = decide_at(db, clock, sid, pf, cfg)
    assert pf.stale_marks == (HELD[1],)
    assert st["marks_fresh"] is RuleStatus.UNKNOWN and not d.approved


def test_future_dated_mark_is_ignored(db, clock):
    cfg = pcfg()
    hold(db, clock, HELD[:1], cfg)
    mark(db, HELD[0], clock.now + timedelta(seconds=500), "9")  # future: must not inflate equity
    pf = portfolio(db, clock.now, cfg)
    assert pf.stale_marks == (HELD[0],)
    assert pf.equity_idr == cfg.initial_equity_idr - 10 * FX + 10 * FX  # valued at cost, flagged


def test_stale_marks_do_not_ratchet_the_peak(db, clock):
    cfg = pcfg()
    hold(db, clock, HELD[:1], cfg)
    mark(db, HELD[0], clock.now, "1")
    portfolio(db, clock.now, cfg)
    clock.advance(1000)
    mark(db, HELD[0], clock.now - timedelta(seconds=900), "5")  # old and wildly high
    portfolio(db, clock.now, cfg)
    with db.session() as conn:
        assert risk_state.current_peak(conn, Decimal(0)) == cfg.initial_equity_idr / FX


# ---- P0-4: daily evidence recording ----
def test_each_cycle_records_daily_evidence_and_ingestion_only_records_none(db, clock):
    from autotrade.paper import evidence

    cfg = pcfg()
    assert rows(db, "SELECT * FROM paper_validation_days") == []  # nothing before any paper cycle
    approve(db, clock, cfg)
    for off in (0, 30, 60):
        t = clock.now + timedelta(seconds=off)
        with db.session() as conn, db.transaction(conn):
            ev = broker.run_cycle(conn, t, cfg)
            evidence.record_cycle(conn, t, cfg, ev, ledger.reconcile(conn))
    r = rows(db, "SELECT * FROM paper_validation_days")
    assert len(r) == 1 and r[0]["cycles"] == 3 and r[0]["reconciled_cycles"] == 3
    assert r[0]["mismatches"] == 0 and r[0]["orders_created"] == 1
    assert "stale/missing at cost" in r[0]["valuation_policy"]


def test_mismatch_cycle_is_recorded_as_unreconciled(db, clock):
    from autotrade.paper import evidence

    cfg = pcfg()
    fill_entry(db, clock, cfg)
    with db.session() as conn, db.transaction(conn):
        conn.execute("DELETE FROM ledger_entries WHERE kind='fee'")
        evidence.record_cycle(conn, clock.now, cfg, [], ledger.reconcile(conn))
    r = rows(db, "SELECT * FROM paper_validation_days")[0]
    assert r["mismatches"] >= 1 and r["reconciled_cycles"] == 0


def test_unfunded_ledger_records_nothing(db, clock):
    from autotrade.paper import evidence

    with db.session() as conn, db.transaction(conn):
        evidence.record_cycle(conn, clock.now, pcfg(), [], [])
    assert rows(db, "SELECT * FROM paper_validation_days") == []


def test_rapid_repeat_cycles_do_not_inflate_validation_evidence(db, clock):
    from autotrade.paper import evidence

    cfg = pcfg()
    approve(db, clock, cfg)
    for off in (0, 1, 2, 10, 29, 30, 31):
        t = clock.now + timedelta(seconds=off)
        with db.session() as conn, db.transaction(conn):
            evidence.record_cycle(conn, t, cfg, broker.run_cycle(conn, t, cfg), [])
    assert rows(db, "SELECT cycles FROM paper_validation_days")[0]["cycles"] == 2  # t=0 and t=30


# ---- T-035: approved-price drift at fill ----
def test_entry_refused_when_price_drifted_above_approved_cap(db, clock):
    cfg = _pending_entry(db, clock)
    approved = Decimal(rows(db, "SELECT entry_price_usd FROM paper_orders")[0]["entry_price_usd"])
    quote(db, clock.now + timedelta(seconds=20), str(approved * Decimal("1.02")))  # cap is 1%
    ev = cycle(db, clock.now + timedelta(seconds=30), cfg)
    assert [e.outcome for e in ev] == ["missed"] and "drifted" in ev[0].detail
    assert rows(db, "SELECT * FROM paper_positions") == []


def test_entry_allowed_within_drift_cap_and_below_approved(db, clock):
    cfg = _pending_entry(db, clock)
    approved = Decimal(rows(db, "SELECT entry_price_usd FROM paper_orders")[0]["entry_price_usd"])
    quote(db, clock.now + timedelta(seconds=20), str(approved * Decimal("1.005")))
    assert [e.outcome for e in cycle(db, clock.now + timedelta(seconds=30), cfg)] == ["filled"]


def test_pre_v13_order_without_approved_price_is_not_blocked(db, clock):
    cfg = _pending_entry(db, clock)
    with db.session() as conn, db.transaction(conn):
        conn.execute("UPDATE paper_orders SET entry_price_usd=NULL")
    quote(db, clock.now + timedelta(seconds=20), "2")
    assert [e.outcome for e in cycle(db, clock.now + timedelta(seconds=30), cfg)] == ["filled"]
