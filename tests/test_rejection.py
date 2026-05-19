"""Tests for the touch-based ITM rejection detector that powers the gamma-scalp entry."""

import pytest

from algorithm.rejection import (
    RejectionSide,
    detect_rejection,
    opposite_side,
)


def _series_with_touch_after_spike(baseline: float = 100.0, spike: float = 110.0):
    """Build a 25-candle series whose 18-EMA settles near the baseline and
    whose final close is within ~1 point of that EMA after a brief spike.

    Mechanic:
      - 18 candles at baseline (EMA seed = baseline)
      - 2 candles at spike (EMA bumps up by ~2)
      - 4 candles back at baseline (EMA decays partway back)
      - 1 final candle at baseline + 0.5 (within touch band of EMA)
    """
    return [baseline] * 18 + [spike] * 2 + [baseline] * 4 + [baseline + 0.5]


def _flat_series(value: float, length: int = 25):
    return [value] * length


class TestTouchEntry:
    def test_no_signal_when_insufficient_history(self):
        sig = detect_rejection(
            [100.0, 102.0], timeframe_min=5, side=RejectionSide.ITM_CE,
            lookback=10,
        )
        assert not sig.fired
        assert "insufficient" in sig.reason

    def test_fires_when_premium_touches_ema_after_being_above(self):
        closes = _series_with_touch_after_spike()
        sig = detect_rejection(
            closes, timeframe_min=5, side=RejectionSide.ITM_CE,
            touch_band_points=1.0, lookback=10,
        )
        assert sig.fired, sig.reason
        assert sig.side == RejectionSide.ITM_CE
        assert abs(sig.current_close - sig.ema_value) <= 1.0

    def test_no_signal_when_close_outside_touch_band(self):
        # Same setup but final close is 8 points below EMA — outside band.
        closes = _series_with_touch_after_spike()[:-1] + [92.0]
        sig = detect_rejection(
            closes, timeframe_min=5, side=RejectionSide.ITM_CE,
            touch_band_points=1.0, lookback=10,
        )
        assert not sig.fired

    def test_no_signal_when_never_above_ema_in_window(self):
        """Flat series at EMA level — the 'was above' filter blocks repeat triggers."""
        closes = _flat_series(100.0)
        sig = detect_rejection(
            closes, timeframe_min=5, side=RejectionSide.ITM_CE,
            touch_band_points=1.0, lookback=10,
        )
        assert not sig.fired

    def test_drawdown_pct_recorded_in_signal(self):
        closes = _series_with_touch_after_spike()
        sig = detect_rejection(
            closes, timeframe_min=5, side=RejectionSide.ITM_CE,
            touch_band_points=1.0, lookback=10,
        )
        assert sig.fired
        # Informational: pre-touch drawdown is reported even though not used
        # as an entry filter.
        assert sig.drawdown_pct >= 0
        assert sig.local_high >= sig.current_close

    def test_signal_carries_timeframe_and_side(self):
        closes = _series_with_touch_after_spike()
        sig = detect_rejection(
            closes, timeframe_min=15, side=RejectionSide.ITM_PE,
            touch_band_points=1.0, lookback=10,
        )
        assert sig.fired
        assert sig.timeframe_min == 15
        assert sig.side == RejectionSide.ITM_PE


class TestOppositeSide:
    def test_ce_rejection_maps_to_pe(self):
        assert opposite_side(RejectionSide.ITM_CE) == "PE"

    def test_pe_rejection_maps_to_ce(self):
        assert opposite_side(RejectionSide.ITM_PE) == "CE"

    def test_none_maps_to_none(self):
        assert opposite_side(RejectionSide.NONE) is None
