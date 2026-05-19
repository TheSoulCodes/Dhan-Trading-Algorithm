import os
import tempfile

import pytest

from algorithm.execution import PaperTrader
from algorithm.state import TradeContext
from strategy import config


def make_context(entry_premium: float = 100.0, current_sl: float = 87.5) -> TradeContext:
    return TradeContext(
        entry_time="2026-05-15 10:00:00",
        strike="NIFTY26MAY24500CE",
        option_security_id="999999",
        option_exchange_segment="NSE_FNO",
        option_type="CE",
        timeframe_used="5m",
        timeframe_min=5,
        entry_premium=entry_premium,
        atm_premium_at_entry=120.0,
        vix_at_entry=15.0,
        ema_used=18,
        lots=1,
        atm_side_security_id="888888",
        current_sl=current_sl,
    )


@pytest.fixture
def trader():
    with tempfile.TemporaryDirectory() as tmpdir:
        yield PaperTrader(
            log_file=os.path.join(tmpdir, "t.csv"),
            stats_file=os.path.join(tmpdir, "s.csv"),
        )


class TestTrailingSL:
    def test_sl_hit_when_price_drops_below_sl(self, trader):
        ctx = make_context(entry_premium=100.0, current_sl=87.5)
        assert trader.process_trailing_sl(ctx, current_premium=87.0, is_expiry=False) is True

    def test_no_hit_when_price_above_sl(self, trader):
        ctx = make_context(entry_premium=100.0, current_sl=87.5)
        assert trader.process_trailing_sl(ctx, current_premium=95.0, is_expiry=False) is False

    def test_trail_to_breakeven(self, trader):
        ctx = make_context(entry_premium=100.0, current_sl=87.5)
        # 6% profit → 106 → trail to entry (100)
        trader.process_trailing_sl(ctx, current_premium=106.5, is_expiry=False)
        assert ctx.current_sl == pytest.approx(100.0)
        assert ctx.sl_level == 1

    def test_trail_to_l2(self, trader):
        ctx = make_context(entry_premium=100.0, current_sl=87.5)
        # 10% profit → SL to +5% = 105
        trader.process_trailing_sl(ctx, current_premium=110.0, is_expiry=False)
        assert ctx.current_sl == pytest.approx(105.0)
        assert ctx.sl_level == 2

    def test_sl_only_moves_up_never_down(self, trader):
        ctx = make_context(entry_premium=100.0, current_sl=87.5)
        # Trail to L2 then call again with a lower profit.
        trader.process_trailing_sl(ctx, current_premium=110.0, is_expiry=False)
        prior_sl = ctx.current_sl
        prior_level = ctx.sl_level
        trader.process_trailing_sl(ctx, current_premium=106.0, is_expiry=False)
        assert ctx.current_sl == prior_sl
        assert ctx.sl_level == prior_level

    def test_l5_only_triggers_on_expiry(self, trader):
        ctx = make_context(entry_premium=100.0, current_sl=87.5)
        # 100% profit on a non-expiry day → max level should be L4 (50% trigger),
        # SL to +30% = 130.
        trader.process_trailing_sl(ctx, current_premium=200.0, is_expiry=False)
        assert ctx.sl_level == 4
        assert ctx.current_sl == pytest.approx(130.0)

    def test_l5_on_expiry_day(self, trader):
        ctx = make_context(entry_premium=100.0, current_sl=87.5)
        # 100% on expiry day → L5, SL to +60% = 160
        trader.process_trailing_sl(ctx, current_premium=200.0, is_expiry=True)
        assert ctx.sl_level == 5
        assert ctx.current_sl == pytest.approx(160.0)

    def test_max_profit_pct_tracked(self, trader):
        ctx = make_context(entry_premium=100.0, current_sl=87.5)
        trader.process_trailing_sl(ctx, 120.0, is_expiry=False)
        trader.process_trailing_sl(ctx, 110.0, is_expiry=False)
        assert ctx.max_profit_pct == pytest.approx(20.0)
