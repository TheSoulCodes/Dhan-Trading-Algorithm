import math

import pytest

from algorithm import indicators
from strategy import config


class TestEMA:
    def test_returns_none_when_insufficient_data(self):
        assert indicators.calculate_ema([1.0, 2.0], 5) is None
        assert indicators.calculate_ema([], 1) is None

    def test_ema_of_constant_series_is_the_constant(self):
        assert indicators.calculate_ema([5.0] * 20, 5) == pytest.approx(5.0)

    def test_ema_responds_to_recent_prices(self):
        # An increasing series should produce an EMA between min and max.
        prices = [float(i) for i in range(1, 21)]
        ema = indicators.calculate_ema(prices, 5)
        assert ema is not None
        assert min(prices) < ema < max(prices)
        # Recent values should pull EMA closer to the end of the series than
        # to the beginning.
        assert ema > sum(prices) / len(prices)

    def test_ema_known_value(self):
        # First-pass EMA is the SMA of the first `period` prices; subsequent
        # values use 2/(period+1). For [1..10] period=5:
        #   seed = mean(1..5) = 3.0
        #   mult = 2/6 = 0.3333...
        prices = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
        ema = indicators.calculate_ema(prices, 5)
        mult = 2 / 6
        expected = 3.0
        for p in prices[5:]:
            expected = (p - expected) * mult + expected
        assert ema == pytest.approx(expected)


class TestChoppyMarket:
    def test_true_when_range_below_threshold(self):
        highs = [100.0, 100.5, 101.0]
        lows = [99.0, 99.5, 99.0]
        closes = [99.5, 100.0, 100.0]
        # range = (101 - 99) / mean(closes) ~ 2/99.83 = 2.0%
        # min_range_pct = 5 → choppy
        assert indicators.check_choppy_market(highs, lows, closes, min_range_pct=5.0)

    def test_false_when_range_exceeds_threshold(self):
        highs = [100.0, 110.0, 120.0]
        lows = [90.0, 95.0, 100.0]
        closes = [95.0, 100.0, 110.0]
        # range ≈ 30 / 101.67 ≈ 29% > 5
        assert not indicators.check_choppy_market(highs, lows, closes, min_range_pct=5.0)

    def test_returns_true_on_empty_input(self):
        assert indicators.check_choppy_market([], [], [], 1.0)

    def test_returns_true_on_zero_average(self):
        assert indicators.check_choppy_market([0.0], [0.0], [0.0], 1.0)


class TestNineEmaSeparation:
    def test_separation_pct(self):
        sep = indicators.calculate_9_ema_separation(ema9=100.0, recent_lows=[95.0, 96.0, 97.0])
        assert sep == pytest.approx((100.0 - 95.0) / 100.0 * 100.0)

    def test_returns_zero_for_empty_input(self):
        assert indicators.calculate_9_ema_separation(100.0, []) == 0.0


class TestVelocity:
    def test_returns_abs_pct_change(self):
        closes = [100.0, 101.0, 102.0, 105.0]
        # current=105, past=100, change=5%
        assert indicators.calculate_velocity_pct(closes, 3) == pytest.approx(5.0)

    def test_handles_drop(self):
        closes = [105.0, 102.0, 100.0]
        # current=100, past=105, change=4.76% (abs)
        v = indicators.calculate_velocity_pct(closes, 2)
        assert v == pytest.approx(abs((100.0 - 105.0) / 105.0) * 100.0)

    def test_zero_when_insufficient_data(self):
        assert indicators.calculate_velocity_pct([1.0, 2.0], 5) == 0.0


class TestStrikeSelection:
    def test_expiry_day_returns_otm1(self):
        assert indicators.determine_strike_selection(
            vix_change_pct=0.0, is_expiry_day=True, config=config
        ) == config.EXPIRY_DAY_STRIKE_OTM

    def test_normal_low_vix_returns_default(self):
        assert indicators.determine_strike_selection(
            vix_change_pct=0.0, is_expiry_day=False, config=config
        ) == config.NORMAL_DAY_STRIKE_OTM_DEFAULT

    def test_high_vix_returns_deeper_otm(self):
        result = indicators.determine_strike_selection(
            vix_change_pct=config.VIX_ACTIVATION_PCT + 1, is_expiry_day=False, config=config
        )
        assert result == config.NORMAL_DAY_STRIKE_OTM_HIGH_VIX

    def test_very_high_vix_returns_deepest_otm(self):
        result = indicators.determine_strike_selection(
            vix_change_pct=config.VIX_HIGH_VOL_PCT + 1, is_expiry_day=False, config=config
        )
        assert result == config.NORMAL_DAY_STRIKE_OTM_VERY_HIGH_VIX


class TestTimeframe:
    def test_fast_velocity_picks_fast(self):
        result = indicators.determine_timeframe(
            velocity_pct=config.VELOCITY_FAST_PCT + 1, vix_change_pct=0.0, config=config
        )
        assert result == config.TF_FAST

    def test_slow_velocity_picks_slow(self):
        result = indicators.determine_timeframe(
            velocity_pct=0.0, vix_change_pct=0.0, config=config
        )
        assert result == config.TF_SLOW

    def test_high_vix_upgrades_moderate_to_fast(self):
        result = indicators.determine_timeframe(
            velocity_pct=config.VELOCITY_MODERATE_PCT + 1,
            vix_change_pct=config.VIX_ACTIVATION_PCT + 1,
            config=config,
        )
        assert result == config.TF_FAST

    def test_low_vix_downgrades_moderate_to_slow(self):
        result = indicators.determine_timeframe(
            velocity_pct=config.VELOCITY_MODERATE_PCT + 1,
            vix_change_pct=-(config.VIX_ACTIVATION_PCT + 1),
            config=config,
        )
        assert result == config.TF_SLOW
