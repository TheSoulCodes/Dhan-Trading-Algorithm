"""Higher-timeframe directional bias from deep-ITM CE and PE behavior.

The strategy direction (CALL vs PUT) is gated by reading deep-ITM CE and
deep-ITM PE on the 15-minute chart. Deep-ITM contracts have delta near 1
so their premium is a clean proxy for spot direction with very little
noise from theta, vega, or gamma.

Bias rule (default — "close vs 18 EMA on each side"):

    bullish if ITM_CE_close > ITM_CE_18EMA  AND  ITM_PE_close < ITM_PE_18EMA
    bearish if ITM_CE_close < ITM_CE_18EMA  AND  ITM_PE_close > ITM_PE_18EMA
    flat    otherwise (mixed signal / not enough data)

Only bullish or bearish bias allows entries — flat skips the cycle.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass
from typing import Optional

from algorithm import indicators
from algorithm.data_manager import DataManager

logger = logging.getLogger("algorithm.bias")


class Bias(str, enum.Enum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    FLAT = "FLAT"          # mixed signal — no trade
    UNKNOWN = "UNKNOWN"    # not enough data yet


@dataclass(frozen=True)
class BiasReading:
    bias: Bias
    itm_ce_close: Optional[float]
    itm_ce_ema: Optional[float]
    itm_pe_close: Optional[float]
    itm_pe_ema: Optional[float]
    reason: str

    @property
    def allows_trading(self) -> bool:
        return self.bias in (Bias.BULLISH, Bias.BEARISH)


def compute_htf_bias(
    data_manager: DataManager,
    itm_ce_security_id: str,
    itm_pe_security_id: str,
    htf_minutes: int,
    ema_period: int,
    min_candles: int,
) -> BiasReading:
    """Read the most recent closed candles for the deep-ITM CE and PE on
    the HTF and compute bias."""
    ce_closes = data_manager.get_closed_closes(itm_ce_security_id, htf_minutes, min_candles + 5)
    pe_closes = data_manager.get_closed_closes(itm_pe_security_id, htf_minutes, min_candles + 5)

    if len(ce_closes) < min_candles or len(pe_closes) < min_candles:
        return BiasReading(
            Bias.UNKNOWN, None, None, None, None,
            reason=f"insufficient HTF candles (ce={len(ce_closes)}, pe={len(pe_closes)}, need {min_candles})",
        )

    ce_ema = indicators.calculate_ema(ce_closes, ema_period)
    pe_ema = indicators.calculate_ema(pe_closes, ema_period)
    if ce_ema is None or pe_ema is None:
        return BiasReading(
            Bias.UNKNOWN, ce_closes[-1], None, pe_closes[-1], None,
            reason="EMA could not be computed",
        )

    ce_close = ce_closes[-1]
    pe_close = pe_closes[-1]
    ce_above_ema = ce_close > ce_ema
    pe_above_ema = pe_close > pe_ema

    # Bullish: CE strengthening (above EMA) AND PE weakening (below EMA).
    if ce_above_ema and not pe_above_ema:
        return BiasReading(
            Bias.BULLISH, ce_close, ce_ema, pe_close, pe_ema,
            reason="ITM CE above EMA, ITM PE below EMA",
        )
    # Bearish: PE strengthening AND CE weakening.
    if pe_above_ema and not ce_above_ema:
        return BiasReading(
            Bias.BEARISH, ce_close, ce_ema, pe_close, pe_ema,
            reason="ITM PE above EMA, ITM CE below EMA",
        )
    return BiasReading(
        Bias.FLAT, ce_close, ce_ema, pe_close, pe_ema,
        reason="both sides on the same side of their EMA — no clear flow",
    )
