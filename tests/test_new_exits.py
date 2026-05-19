"""Tests for the spec-aligned exit logic: Premium Delta + ATM-against (P1) +
max-hold + delta-exit cooldown."""

from datetime import datetime, timedelta

import pytest

from algorithm.state import TradeContext
from algorithm.execution import PaperTrader
from strategy import config


def make_ctx(**kw) -> TradeContext:
    base = dict(
        entry_time="2026-05-15 10:00:00",
        strike="NIFTY26MAY24500CE",
        option_security_id="999999",
        option_exchange_segment="NSE_FNO",
        option_type="CE",
        timeframe_used="5m",
        timeframe_min=5,
        entry_premium=100.0,
        atm_premium_at_entry=150.0,
        vix_at_entry=15.0,
        ema_used=18,
        lots=1,
        atm_side_security_id="888888",
        current_sl=87.5,
    )
    base.update(kw)
    return TradeContext(**base)


class TestPremiumDeltaRatio:
    def test_no_drop_returns_none(self):
        ctx = make_ctx()
        # ATM has not dropped from entry — ratio undefined
        assert ctx.delta_exit_ratio(current_otm=110.0, current_atm=150.0) is None
        assert ctx.delta_exit_ratio(current_otm=110.0, current_atm=160.0) is None

    def test_partial_capture(self):
        # ATM dropped 40 (150→110), OTM up 30 (100→130) → ratio 0.75
        ctx = make_ctx()
        ratio = ctx.delta_exit_ratio(current_otm=130.0, current_atm=110.0)
        assert ratio == pytest.approx(0.75)

    def test_full_capture(self):
        # OTM gain equals ATM drop → ratio 1.0
        ctx = make_ctx()
        ratio = ctx.delta_exit_ratio(current_otm=130.0, current_atm=120.0)
        assert ratio == pytest.approx(30.0 / 30.0)


class TestLotsApplyToPnL:
    def test_paper_trader_scales_qty_by_lots(self, tmp_path):
        t = PaperTrader(log_file=str(tmp_path / "trades.csv"))
        ctx = make_ctx(lots=2)
        # NIFTY lot = 50, lots = 2 → qty = 100. Exit at +20.
        t.log_trade(ctx, exit_time="2026-05-15 11:00:00", exit_premium=120.0, exit_reason="target_30")
        # Gross PnL = (120-100) × 100 = ₹2000 (before charges).
        assert t.gross_pnl == pytest.approx(2000.0)


class TestMaxHoldConfig:
    def test_per_tf_defaults(self):
        # The spec implementation timing — 1m holds shorter than 5m.
        assert config.MAX_HOLD_MINUTES_BY_TF[1] <= config.MAX_HOLD_MINUTES_BY_TF[5]


class TestCooldownAfterDeltaExit:
    def test_delta_exit_cooldown_is_longer(self):
        assert config.COOLDOWN_MINUTES_AFTER_DELTA > config.COOLDOWN_MINUTES
