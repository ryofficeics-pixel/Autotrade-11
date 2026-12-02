"""T-032: the backtester and the paper broker must price the same tick path identically.

Documented, intentional differences (not asserted equal):
- failed-tx draw label/kind differ (backtest seed "m5"/"tx" vs paper draw_label/"entry|exit"), so
  the parity cases use failed_tx_rate = 0;
- the broker also enforces the kill switch, fill-time quote age, approved-price drift and
  persistent ledger reconciliation; the replay has no wall clock and no persisted halt;
- the backtester never fails an exit transaction; the broker can (fee paid, retried after backoff).
"""

from datetime import timedelta
from decimal import Decimal

from autotrade.backtest.config import BacktestConfig
from autotrade.backtest.data import Tick
from autotrade.backtest.engine import Result, _Pending, _try_enter
from autotrade.paper import ledger
from autotrade.paper.execution_model import FillParams, sell_fill
from tests.conftest import MINT
from tests.unit.test_paper import FX, approve, cycle, pcfg, quote, rows

PRICE, LIQ = Decimal(2), Decimal(50000)


def test_entry_fill_matches_backtester_on_the_same_tick(db, clock):
    cfg = pcfg()
    d = approve(db, clock, cfg)
    cycle(db, clock.now, cfg)
    t = clock.now + timedelta(seconds=20)
    quote(db, t, str(PRICE), str(LIQ))
    cycle(db, clock.now + timedelta(seconds=30), cfg)

    bt = BacktestConfig(slippage_buffer=cfg.paper.slippage_buffer, failed_tx_rate=Decimal(0))
    deposit = cfg.initial_equity_idr / FX
    res = Result(start=t, end=t, initial_equity=deposit)
    pend = _Pending(
        MINT,
        clock.now,
        t,
        t + timedelta(seconds=300),
        d.notional_usd,
        d.stop_price_usd,
        Decimal(0),
    )
    open_pos: dict = {}
    cash_after = _try_enter(res, bt, cfg.risk, Tick(t, MINT, PRICE, LIQ), pend, open_pos, deposit)
    pos = open_pos[MINT]

    fill = rows(db, "SELECT * FROM paper_fills")[0]
    held = rows(db, "SELECT * FROM paper_positions")[0]
    assert Decimal(fill["fill_price"]) == pos.entry_fill
    assert Decimal(held["qty"]) == pos.qty
    assert Decimal(held["entry_cost_usd"]) == pos.entry_cost
    with db.session() as conn:
        assert ledger.cash(conn) == cash_after  # same cash after the same entry


def test_exit_pnl_matches_backtester_formula(db, clock):
    cfg = pcfg()
    d = approve(db, clock, cfg)
    cycle(db, clock.now, cfg)
    quote(db, clock.now + timedelta(seconds=20), str(PRICE), str(LIQ))
    cycle(db, clock.now + timedelta(seconds=30), cfg)
    held = rows(db, "SELECT * FROM paper_positions")[0]
    qty, cost, entry_cost = (Decimal(held[k]) for k in ("qty", "cost_basis_usd", "entry_cost_usd"))

    t = clock.now + timedelta(seconds=90)
    quote(db, t, "1.5", str(LIQ))  # below the stop => exit
    cycle(db, t + timedelta(seconds=1), cfg)
    quote(db, t + timedelta(seconds=20), "1.4", str(LIQ))
    cycle(db, t + timedelta(seconds=30), cfg)

    fp = FillParams(
        cfg.risk.dex_fee_fraction,
        cfg.risk.network_fee_usd,
        cfg.paper.slippage_buffer,
        cfg.risk.max_price_impact_fraction,
    )
    sell = sell_fill(Decimal("1.4"), LIQ, qty, fp)  # what the backtester's close() computes
    expected = sell.proceeds - sell.fee - cost - entry_cost
    closed = rows(db, "SELECT * FROM paper_positions")[0]
    assert Decimal(closed["realized_pnl_usd"]) == expected
    assert d.notional_usd == cost
    with db.session() as conn:
        assert ledger.reconcile(conn) == []
