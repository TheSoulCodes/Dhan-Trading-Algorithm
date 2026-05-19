"""ITM rejection detector — entry trigger for the gamma-scalp strategy.

Entry fires the moment the ITM premium TOUCHES (closes within a small band
of) its 9 or 18 EMA on the HTF chart. The 10–20% drawdown the trader
observes is the PREDICTED move that follows; we don't wait for it to
confirm — by the time it would, the OTM gamma spike has already started.

Why this works (concept):
  - ITM premium repeatedly testing its EMA is a high-information moment.
  - Each touch is a chance for the trend to reject (continue lower for an
    uptrend, or fail through support for a downtrend).
  - The OTM on the opposite side has peak gamma exposure when spot is
    moving — taking the bet AT the touch captures the move from the start
    instead of after it's been partially given away.

Filter we apply to avoid noise:
  - The premium must have been ABOVE the EMA at least once in the recent
    lookback window. This kills back-to-back triggers when ITM premium is
    consolidating flat AT the EMA.

When detected on ITM CE → buy OPPOSITE-side OTM PE.
When detected on ITM PE → buy OPPOSITE-side OTM CE.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import List, Optional, Tuple

from algorithm import indicators


class RejectionSide(str, enum.Enum):
    NONE = "NONE"
    ITM_CE = "ITM_CE"   # ITM CE touched its EMA → buy OTM PE
    ITM_PE = "ITM_PE"   # ITM PE touched its EMA → buy OTM CE


@dataclass(frozen=True)
class RejectionSignal:
    side: RejectionSide
    ema_period: int          # 9 or 18 — which EMA the premium touched
    timeframe_min: int       # TF the signal fired on
    current_close: float
    ema_value: float
    local_high: float        # informational — peak before the touch
    drawdown_pct: float      # informational — pre-touch drawdown so far
    reason: str

    @property
    def fired(self) -> bool:
        return self.side != RejectionSide.NONE


def detect_rejection(
    closes: List[float],
    timeframe_min: int,
    side: RejectionSide,
    *,
    ema_periods: Tuple[int, ...] = (9, 18),
    touch_band_points: float = 1.0,
    lookback: int = 10,
) -> RejectionSignal:
    """Apply the touch-entry rule to a single ITM side's premium series.

    A signal fires when:
      1. The current close is within ``touch_band_points`` of the 9 or 18 EMA.
      2. The premium was above the EMA at least once in the last ``lookback``
         candles (proves the touch is from real range — not flat-line noise).
    """
    if len(closes) < max(max(ema_periods) + 1, lookback + 1):
        return _no_signal(side, timeframe_min, "insufficient candles")

    current = closes[-1]
    window = closes[-lookback:-1]  # exclude current candle from "was above" check
    if not window:
        return _no_signal(side, timeframe_min, "empty lookback window")
    local_high = max(window)

    for period in ema_periods:
        ema = indicators.calculate_ema(closes, period)
        if ema is None or ema <= 0:
            continue
        # Touch: current close is within the EMA touch band.
        if abs(current - ema) > touch_band_points:
            continue
        # Must have been elevated above the EMA recently — avoids triggering
        # on the second/third candle of a flat consolidation at the EMA.
        if not any(p > ema for p in window):
            continue
        drawdown_pct = ((local_high - current) / local_high * 100.0) if local_high > 0 else 0.0
        return RejectionSignal(
            side=side,
            ema_period=period,
            timeframe_min=timeframe_min,
            current_close=current,
            ema_value=ema,
            local_high=local_high,
            drawdown_pct=drawdown_pct,
            reason=(
                f"close {current:.2f} within ±{touch_band_points} of EMA{period} {ema:.2f}; "
                f"pre-touch high {local_high:.2f} (drawdown {drawdown_pct:.2f}%)"
            ),
        )
    return _no_signal(side, timeframe_min, "no EMA touch in band")


def _no_signal(side: RejectionSide, tf: int, reason: str) -> RejectionSignal:
    return RejectionSignal(
        side=RejectionSide.NONE,
        ema_period=0,
        timeframe_min=tf,
        current_close=0.0,
        ema_value=0.0,
        local_high=0.0,
        drawdown_pct=0.0,
        reason=reason,
    )


def opposite_side(rejection: RejectionSide) -> Optional[str]:
    """Map an ITM rejection side to the OTM option type to buy."""
    if rejection == RejectionSide.ITM_CE:
        return "PE"    # bullish thrust exhausted → buy puts
    if rejection == RejectionSide.ITM_PE:
        return "CE"    # bearish thrust exhausted → buy calls
    return None
