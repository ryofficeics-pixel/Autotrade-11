"""Backtester and paper broker must assume the same execution costs, or backtest results say
nothing about paper results (T-032). Shared fill arithmetic is one module; shared *defaults* live
in two config classes, so they are pinned together here."""

from autotrade.backtest.config import BacktestConfig
from autotrade.config import PaperSettings

SHARED = (
    "latency_seconds",
    "max_pending_seconds",
    "max_hold_seconds",
    "slippage_buffer",
    "failed_tx_rate",
    "dead_token_haircut",
    "dead_after_seconds",
)


def test_shared_execution_defaults_match():
    bt, pp = BacktestConfig(), PaperSettings()
    assert {f: getattr(bt, f) for f in SHARED} == {f: getattr(pp, f) for f in SHARED}


def test_both_engines_use_the_one_fill_model():
    import autotrade.backtest.engine as be
    import autotrade.paper.broker as pb
    import autotrade.paper.execution_model as em

    for name in ("buy_fill", "sell_fill", "tx_fails", "FillParams"):
        assert getattr(be, name) is getattr(em, name) is getattr(pb, name)
