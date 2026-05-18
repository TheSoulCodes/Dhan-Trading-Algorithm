"""Indian-market transaction costs for index option scalping.

Charges are conservative defaults sourced from Dhan's contract note guide
(brokerage Rs 20 per executed order, STT 0.1% on options sell premium,
exchange transaction charge 0.05% on premium, SEBI fee, stamp duty 0.003%
on buy notional, GST 18% on brokerage + exchange + SEBI). Override at the
runner level if your broker tariff differs.

References:
    https://dhan.co/charge-list/  (verify against your live contract note)
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CostModel:
    """Per-leg costs assuming buy-to-open then sell-to-close of a long option."""

    brokerage_per_order: float = 20.0          # flat brokerage per executed order
    stt_pct_on_sell_premium: float = 0.001     # 0.10% of sell-side notional (premium × qty)
    exchange_charge_pct: float = 0.0005        # 0.05% of premium on both legs
    sebi_pct: float = 0.000001                 # ~Rs 10 per crore
    stamp_duty_pct_on_buy: float = 0.00003     # 0.003% of buy notional
    gst_pct: float = 0.18                      # GST on (brokerage + exchange + SEBI)

    # Execution slippage. ``slippage_ticks * tick_size`` is added to the buy
    # price and subtracted from the sell price, modelling crossing the spread.
    slippage_ticks: float = 1.0
    tick_size: float = 0.05                    # Nifty option tick = 5 paise

    def round_trip_charges(self, entry_premium: float, exit_premium: float, qty: int) -> float:
        """Total round-trip charges in rupees (brokerage + taxes + fees)."""
        buy_notional = entry_premium * qty
        sell_notional = exit_premium * qty

        brokerage = self.brokerage_per_order * 2
        stt = self.stt_pct_on_sell_premium * sell_notional
        exchange = self.exchange_charge_pct * (buy_notional + sell_notional)
        sebi = self.sebi_pct * (buy_notional + sell_notional)
        stamp = self.stamp_duty_pct_on_buy * buy_notional
        gst = self.gst_pct * (brokerage + exchange + sebi)
        return brokerage + stt + exchange + sebi + stamp + gst

    def apply_slippage_buy(self, mid_price: float) -> float:
        return mid_price + self.slippage_ticks * self.tick_size

    def apply_slippage_sell(self, mid_price: float) -> float:
        return max(0.0, mid_price - self.slippage_ticks * self.tick_size)
