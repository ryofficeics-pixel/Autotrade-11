"""Property-based checks of the money-critical arithmetic and state machines.

Each property states an invariant that must hold for ALL inputs in a realistic range, not just the
hand-picked examples in the unit tests (task T-012)."""

import re
import tempfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from hypothesis import assume, given
from hypothesis import strategies as st

from autotrade.config import AppConfig, PaperSettings, RiskLimits
from autotrade.data.providers.tx_parse import QUOTE_MINTS, parse_wallet_flows
from autotrade.data.storage import repositories as repo
from autotrade.data.storage.db import Database
from autotrade.domain.models import MarketSnapshot, Pool
from autotrade.domain.timeutil import fmt_ts, parse_ts, to_utc
from autotrade.observability.logging import redact
from autotrade.paper import broker, ledger
from autotrade.paper.execution_model import FillParams, buy_fill, sell_fill
from autotrade.risk.engine import evaluate_signal
from autotrade.risk.portfolio import FlatPaperPortfolio
from autotrade.risk.sizing import compute_sizing
from tests.conftest import MINT, MINT2, T0, WALLET, FakeClock

FX = Decimal(16000)


def dec(lo, hi, places=6):
    return st.decimals(
        min_value=Decimal(lo),
        max_value=Decimal(hi),
        places=places,
        allow_nan=False,
        allow_infinity=False,
    )


price = dec("0.000001", "1000000", 6)
liquidity = dec("100", "1e9", 2)
fraction = dec("0.0001", "0.9", 4)


# ---- sizing ----
@given(
    p=price,
    drop=dec("0.01", "0.9", 3),
    liq=liquidity,
    equity=dec("10", "1e6", 2),
    cash_frac=dec("0", "1", 3),
    expo_frac=dec("0", "0.5", 3),
    r=fraction,
)
def test_sizing_never_exceeds_any_cap_or_the_risk_budget(
    p, drop, liq, equity, cash_frac, expo_frac, r
):
    rk = RiskLimits(risk_per_trade_fraction=r)
    stop = p * (1 - drop)
    cash = equity * cash_frac
    exposure = equity * expo_frac
    s = compute_sizing(p, stop, liq, rk, equity_usd=equity, cash_usd=cash, exposure_usd=exposure)
    assert s is not None
    n = s.notional
    if n <= 0:
        return  # no room: the gate rejects; nothing to bound
    assert n <= rk.max_position_fraction * equity
    assert n <= cash - rk.reserve_cash_fraction * equity  # never spends the cash reserve
    assert n <= rk.max_total_exposure_fraction * equity - exposure
    assert 2 * n / liq <= rk.max_price_impact_fraction  # impact cap holds
    d = (p - stop) / p
    worst_case_loss = n * d + 2 * rk.dex_fee_fraction * n + 4 * n * n / liq + 2 * rk.network_fee_usd
    assert worst_case_loss <= equity * r + Decimal("1e-9")  # stop-out loss stays inside the budget
    assert n <= cash  # leverage is zero: never more than the cash held


@given(p=price, liq=liquidity)
def test_invalid_stops_and_liquidity_are_refused(p, liq):
    rk = RiskLimits()
    args = dict(equity_usd=Decimal(100), cash_usd=Decimal(100), exposure_usd=Decimal(0))
    assert compute_sizing(p, p, liq, rk, **args) is None  # stop at price
    assert compute_sizing(p, p * 2, liq, rk, **args) is None  # stop above price
    assert compute_sizing(p, Decimal(0), liq, rk, **args) is None  # stop at zero (d = 1)
    assert compute_sizing(p, p / 2, Decimal(0), rk, **args) is None  # no liquidity


# ---- execution model ----
fee_params = st.builds(
    FillParams,
    dex_fee_fraction=dec("0", "0.05", 4),
    network_fee_usd=dec("0", "1", 4),
    slippage_buffer=dec("0", "0.05", 4),
    max_impact=dec("0.001", "1", 3),
)


@given(mid=price, liq=liquidity, notional=dec("0.01", "1e6", 2), fp=fee_params)
def test_buys_are_never_better_than_mid_and_costs_are_non_negative(mid, liq, notional, fp):
    b = buy_fill(mid, liq, notional, fp)
    if b is None:
        assert 2 * notional / liq > fp.max_impact  # refusal only ever for excess impact
        return
    assert b.fill_price >= mid
    assert b.entry_cost >= fp.network_fee_usd and b.impact >= 0
    assert abs(b.qty * b.fill_price - notional) <= notional * Decimal("1e-20")


@given(mid=price, liq=liquidity, qty=dec("0.000001", "1e9", 6), fp=fee_params)
def test_sells_are_never_better_than_mid_and_never_negative(mid, liq, qty, fp):
    s = sell_fill(mid, liq, qty, fp)
    assert 0 <= s.fill_price <= mid
    assert s.proceeds >= 0 and s.fee >= fp.network_fee_usd
    assert s.proceeds <= qty * mid


@given(mid=price, liq=liquidity, notional=dec("0.01", "1e5", 2), fp=fee_params)
def test_a_round_trip_at_an_unchanged_price_always_loses_money(mid, liq, notional, fp):
    b = buy_fill(mid, liq, notional, fp)
    assume(b is not None)
    s = sell_fill(mid, liq, b.qty, fp)
    assert s.proceeds - s.fee < notional + b.entry_cost  # costs only ever hurt


# ---- the paper ledger under arbitrary price paths ----
quote_step = st.tuples(
    st.integers(min_value=1, max_value=2400),  # seconds since the previous poll
    st.decimals(min_value=Decimal("0.05"), max_value=Decimal("20"), places=4),  # price
    st.sampled_from([Decimal("400"), Decimal("5000"), Decimal("50000"), Decimal("2000000")]),
)


def _make_world(root: Path, clock: FakeClock):
    """Funded ledger + one approved paper intent, built exactly like production does."""
    from tests.unit.test_risk import world

    db = Database(root / "p.sqlite3", clock=clock)
    with db.session() as conn:
        db.migrate(conn)
    sid = world(db, clock)
    cfg = AppConfig(
        risk=RiskLimits(
            usd_idr_rate=FX,
            assumed_edge_fraction=Decimal("0.5"),
            max_price_impact_fraction=Decimal("0.5"),
        ),
        paper=PaperSettings(failed_tx_rate=Decimal("0.3")),
    )
    with db.session() as conn, db.transaction(conn):
        d = evaluate_signal(
            conn, sid, clock.now, cfg, FlatPaperPortfolio(Decimal(1_000_000)).load()
        )
        if d.approved:
            repo.insert_risk_decision(conn, d)
    return db, cfg, d.approved


@given(steps=st.lists(quote_step, min_size=1, max_size=12))
def test_ledger_reconciles_and_cash_never_goes_negative_on_any_price_path(steps):
    clock = FakeClock()
    with tempfile.TemporaryDirectory() as tmp:
        db, cfg, approved = _make_world(Path(tmp), clock)
        assume(approved)
        t = clock.now
        for gap, px, liq in steps:
            t += timedelta(seconds=gap)
            with db.session() as conn, db.transaction(conn):
                repo.insert_snapshot(
                    conn,
                    MarketSnapshot(
                        pool_address=WALLET,
                        base_mint=MINT,
                        quote_mint=MINT2,
                        price_quote="1",
                        price_usd=px,
                        liquidity_usd=liq,
                        source="dexscreener",
                        observed_at=t,
                        received_at=t,
                    ),
                )
                broker.run_cycle(conn, t, cfg)
                assert ledger.reconcile(conn) == []
                assert ledger.cash(conn) >= 0  # spending is bounded by cash held
                opened = conn.execute(
                    "SELECT COUNT(*) FROM paper_positions WHERE closed_at IS NULL"
                ).fetchone()[0]
                assert opened <= 1  # one position per mint
                filled = conn.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0]
                done = conn.execute(
                    "SELECT COUNT(*) FROM paper_orders WHERE status='filled'"
                ).fetchone()[0]
                assert filled == done  # exactly one fill per filled order

        # Replaying the same instant (restart / duplicate trigger) must not create a second entry,
        # a second fill or any money movement. The only legitimate new row is the retry of an
        # exit that FAILED, which is the designed behaviour (a failed exit is retried).
        def snapshot(conn):
            return {
                "entries": conn.execute(
                    "SELECT COUNT(*) FROM paper_orders WHERE kind='entry'"
                ).fetchone()[0],
                "fills": conn.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0],
                "ledger": conn.execute("SELECT COUNT(*) FROM ledger_entries").fetchone()[0],
                "exits": conn.execute(
                    "SELECT COUNT(*) FROM paper_orders WHERE kind='exit'"
                ).fetchone()[0],
                "last_exit": conn.execute(
                    "SELECT status FROM paper_orders WHERE kind='exit' ORDER BY id DESC LIMIT 1"
                ).fetchone(),
            }

        with db.session() as conn, db.transaction(conn):
            before = snapshot(conn)
            broker.run_cycle(conn, t, cfg)
            after = snapshot(conn)
            assert {k: before[k] for k in ("entries", "fills", "ledger")} == {
                k: after[k] for k in ("entries", "fills", "ledger")
            }
            if after["exits"] != before["exits"]:
                assert before["last_exit"] is not None and before["last_exit"][0] == "failed"
                assert after["exits"] == before["exits"] + 1


# ---- idempotent ingestion ----
@given(n=st.integers(min_value=1, max_value=6), px=price)
def test_snapshot_ingestion_is_idempotent(n, px):
    clock = FakeClock()
    with tempfile.TemporaryDirectory() as tmp:
        db = Database(Path(tmp) / "i.sqlite3", clock=clock)
        with db.session() as conn:
            db.migrate(conn)
        snap = MarketSnapshot(
            pool_address=WALLET,
            base_mint=MINT,
            quote_mint=MINT2,
            price_quote="1",
            price_usd=px,
            source="s",
            observed_at=T0,
            received_at=T0,
        )
        with db.session() as conn, db.transaction(conn):
            repo.upsert_pool(
                conn,
                Pool(
                    address=WALLET,
                    dex="d",
                    base_mint=MINT,
                    quote_mint=MINT2,
                    source="s",
                    observed_at=T0,
                    received_at=T0,
                ),
            )
            outcomes = [repo.insert_snapshot(conn, snap) for _ in range(n)]
            rows = conn.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0]
        assert rows == 1 and outcomes[0] is repo.Outcome.INSERTED
        assert all(o is repo.Outcome.DUPLICATE for o in outcomes[1:])


# ---- time, secrets, parsing ----
@given(
    dt=st.datetimes(
        min_value=datetime(2000, 1, 1), max_value=datetime(2100, 1, 1), timezones=st.timezones()
    )
)
def test_timestamps_roundtrip_through_utc_text(dt):
    assert parse_ts(fmt_ts(dt)) == to_utc(dt)
    assert to_utc(to_utc(dt)) == to_utc(dt)
    later = to_utc(dt) + timedelta(microseconds=1)  # (wall-clock + across a DST fold is not UTC)
    assert fmt_ts(dt) < fmt_ts(later)  # text order == time order
    assert to_utc(dt).tzinfo is UTC


@given(
    key=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=16, max_size=40),
    host=st.from_regex(r"[a-z]{3,10}\.(com|io|test)", fullmatch=True),
)
def test_redaction_never_leaks_urls_or_inline_keys(key, host):
    text = f"failed https://{host}/v2/{key}?api-key={key} and token={key}"
    out = redact(text)
    assert key not in out and host not in out


@given(
    deltas=st.dictionaries(
        st.sampled_from([MINT, MINT2, WALLET, *QUOTE_MINTS]),
        st.integers(min_value=-(10**12), max_value=10**12),
        max_size=4,
    ),
    fee=st.integers(min_value=0, max_value=10**6),
    sol=st.integers(min_value=-(10**10), max_value=10**10),
)
def test_transaction_parsing_never_raises_and_swaps_have_opposite_legs(deltas, fee, sol):
    owner = "11111111111111111111111111111111"
    pre, post = [], []
    for i, (mint, d) in enumerate(deltas.items()):
        base = 10**13
        pre.append(
            {
                "accountIndex": i + 1,
                "mint": mint,
                "owner": owner,
                "uiTokenAmount": {"amount": str(base), "decimals": 6},
            }
        )
        post.append(
            {
                "accountIndex": i + 1,
                "mint": mint,
                "owner": owner,
                "uiTokenAmount": {"amount": str(base + d), "decimals": 6},
            }
        )
    tx = {
        "meta": {
            "err": None,
            "fee": fee,
            "preBalances": [10**12],
            "postBalances": [10**12 + sol],
            "preTokenBalances": pre,
            "postTokenBalances": post,
        },
        "transaction": {"message": {"accountKeys": [owner]}},
    }
    kind, legs = parse_wallet_flows(tx, owner)
    assert kind in {"swap", "transfer", "failed", "unparsed"}
    assert (len(legs) == 1) == (kind == "swap") and (kind == "swap" or not legs)
    for leg in legs:
        assert (leg.token_delta_raw > 0) == (leg.counter_delta_raw < 0)  # paid for what was got
        assert leg.mint not in QUOTE_MINTS


def test_property_module_has_no_secret_like_literals():
    assert not re.search(r"sk-[A-Za-z0-9]{20,}", Path(__file__).read_text())
