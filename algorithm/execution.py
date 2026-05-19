import csv
import logging
import os
import threading
from typing import Optional

from strategy import config
from algorithm.state import TradeContext

logger = logging.getLogger("algorithm.execution")


class PaperTrader:
    def __init__(
        self,
        log_file: str = config.LOG_FILE_PATH,
        stats_file: str = config.LOG_DAILY_STATS_PATH,
        cost_model: Optional["object"] = None,
        ledger: Optional["object"] = None,
    ):
        self.log_file = log_file
        self.stats_file = stats_file
        self.cost_model = cost_model  # backtest.costs.CostModel or None for zero-cost paper
        self.ledger = ledger          # algorithm.ledger.TradeLedger or None
        self._csv_lock = threading.Lock()
        self._ensure_files()

        self.daily_realised_pnl = 0.0
        self.gross_pnl = 0.0
        self.total_charges = 0.0
        self.wins = 0
        self.losses = 0

    def _ensure_files(self):
        if not os.path.exists(self.log_file):
            with open(self.log_file, 'w', newline='') as f:
                writer = csv.writer(f)
                writer.writerow([
                    "entry_time", "exit_time", "timeframe_used", "strike",
                    "entry_premium", "exit_premium", "sl_level_at_exit",
                    "exit_reason", "vix_at_entry", "ema_used",
                    "atm_premium_at_entry", "gross_pnl_rupees", "charges_rupees",
                    "net_pnl_rupees", "pnl_pct",
                ])

    def _lot_size(self, strike: str) -> int:
        # TODO: source lot size from the instrument master rather than guessing
        # by name — both Nifty and Sensex lot sizes are revised periodically.
        if "NIFTY" in strike.upper():
            return 50
        if "SENSEX" in strike.upper() or "BSX" in strike.upper():
            return 10
        return 1

    def log_trade(
        self,
        context: TradeContext,
        exit_time: str,
        exit_premium: float,
        exit_reason: str,
    ):
        lot_size = self._lot_size(context.strike)
        lots = getattr(context, "lots", 1) or 1
        qty = lot_size * lots
        gross_pnl = (exit_premium - context.entry_premium) * qty
        charges = (
            self.cost_model.round_trip_charges(context.entry_premium, exit_premium, qty)
            if self.cost_model is not None
            else 0.0
        )
        net_pnl = gross_pnl - charges
        pnl_pct = (
            (net_pnl / (context.entry_premium * qty)) * 100.0
            if context.entry_premium > 0
            else 0.0
        )

        self.gross_pnl += gross_pnl
        self.total_charges += charges
        self.daily_realised_pnl += net_pnl
        if net_pnl >= 0:
            self.wins += 1
        else:
            self.losses += 1

        row = [
            context.entry_time, exit_time, context.timeframe_used, context.strike,
            f"{context.entry_premium:.2f}", f"{exit_premium:.2f}", context.sl_level,
            exit_reason, f"{context.vix_at_entry:.2f}", context.ema_used,
            f"{context.atm_premium_at_entry:.2f}",
            f"{gross_pnl:.2f}", f"{charges:.2f}", f"{net_pnl:.2f}",
            f"{pnl_pct:.2f}%",
        ]
        with self._csv_lock, open(self.log_file, 'a', newline='') as f:
            csv.writer(f).writerow(row)

        if self.ledger is not None:
            try:
                self.ledger.record_trade(
                    context=context,
                    exit_time=exit_time,
                    exit_premium=exit_premium,
                    exit_reason=exit_reason,
                    qty=qty,
                    gross_pnl=gross_pnl,
                    charges=charges,
                    net_pnl=net_pnl,
                )
            except Exception:
                logger.exception("Ledger write failed")

        logger.info(
            f"TRADE CLOSED: {context.strike} | Reason: {exit_reason} | "
            f"Net PnL: {pnl_pct:.2f}% (₹{net_pnl:.2f}, gross ₹{gross_pnl:.2f}, charges ₹{charges:.2f})"
        )

    def process_trailing_sl(
        self, context: TradeContext, current_premium: float, is_expiry: bool
    ) -> bool:
        """
        Evaluates the current premium against the trailing SL ladder.
        Updates context in place if trailed.
        Returns True if the Stop Loss was HIT.
        """
        profit_pct = context.get_profit_pct(current_premium)
        context.max_profit_pct = max(context.max_profit_pct, profit_pct)

        if current_premium <= context.current_sl:
            return True

        # The ladder is evaluated top-down. Each rung only fires when the
        # required SL level hasn't already been latched and the new SL beats
        # the current one — guaranteeing SL only moves up.
        if (
            is_expiry
            and config.EXPIRY_100_TARGET_ALLOWED
            and profit_pct >= config.TRAIL_L5_TRIGGER_PCT
        ):
            self._trail(context, level=5, sl_pct=config.TRAIL_L5_SL_PCT)
        elif profit_pct >= config.TRAIL_L4_TRIGGER_PCT:
            self._trail(context, level=4, sl_pct=config.TRAIL_L4_SL_PCT)
        elif profit_pct >= config.TRAIL_L3_TRIGGER_PCT:
            self._trail(context, level=3, sl_pct=config.TRAIL_L3_SL_PCT)
        elif profit_pct >= config.TRAIL_L2_TRIGGER_PCT:
            self._trail(context, level=2, sl_pct=config.TRAIL_L2_SL_PCT)
        elif profit_pct >= config.TRAIL_BREAKEVEN_TRIGGER_PCT:
            self._trail(context, level=1, sl_pct=0.0)

        return False

    @staticmethod
    def _trail(context: TradeContext, level: int, sl_pct: float):
        new_sl_price = context.entry_premium * (1 + sl_pct / 100)
        if context.sl_level < level and new_sl_price > context.current_sl:
            context.current_sl = new_sl_price
            context.sl_level = level
            label = "Breakeven" if sl_pct == 0.0 else f"L{level} (+{sl_pct}%)"
            logger.info(f"SL Trailed to {label} @ {context.current_sl:.2f}")
