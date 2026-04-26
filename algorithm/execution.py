import csv
import os
import logging
from datetime import datetime
from strategy import config
from algorithm.state import TradeContext

logger = logging.getLogger("algorithm.execution")

class PaperTrader:
    def __init__(self, log_file: str = config.LOG_FILE_PATH, stats_file: str = config.LOG_DAILY_STATS_PATH):
        self.log_file = log_file
        self.stats_file = stats_file
        self._ensure_files()
        
        self.daily_realised_pnl = 0.0

    def _ensure_files(self):
        if not os.path.exists(self.log_file):
            with open(self.log_file, 'w', newline='') as f:
                writer = csv.writer(f)
                writer.writerow([
                    "entry_time", "exit_time", "timeframe_used", "strike", 
                    "entry_premium", "exit_premium", "sl_level_at_exit", 
                    "exit_reason", "vix_at_entry", "ema_used", 
                    "atm_premium_at_entry", "pnl_rupees", "pnl_pct"
                ])

    def log_trade(self, context: TradeContext, exit_time: str, exit_premium: float, exit_reason: str):
        pnl_pct = context.get_profit_pct(exit_premium)
        
        # Calculate rough PnL in rupees (assuming 1 lot of Nifty = 50 qty)
        qty = 50 if "NIFTY" in context.strike else 10 # Assuming Sensex lot size
        pnl_rupees = (exit_premium - context.entry_premium) * qty
        
        self.daily_realised_pnl += pnl_rupees
        
        with open(self.log_file, 'a', newline='') as f:
            writer = csv.writer(f)
            writer.writerow([
                context.entry_time, exit_time, context.timeframe_used, context.strike,
                f"{context.entry_premium:.2f}", f"{exit_premium:.2f}", context.sl_level,
                exit_reason, f"{context.vix_at_entry:.2f}", context.ema_used,
                f"{context.atm_premium_at_entry:.2f}", f"{pnl_rupees:.2f}", f"{pnl_pct:.2f}%"
            ])
            
        logger.info(f"TRADE CLOSED: {context.strike} | Reason: {exit_reason} | PnL: {pnl_pct:.2f}% (₹{pnl_rupees:.2f})")

    def process_trailing_sl(self, context: TradeContext, current_premium: float, is_expiry: bool) -> bool:
        """
        Evaluates the current premium against the trailing SL ladder.
        Updates context if trailed.
        Returns True if the Stop Loss was HIT.
        """
        profit_pct = context.get_profit_pct(current_premium)
        context.max_profit_pct = max(context.max_profit_pct, profit_pct)

        # Check if hit SL
        if current_premium <= context.current_sl:
            return True

        # Check Trailing ladder upgrades
        if is_expiry and config.EXPIRY_100_TARGET_ALLOWED and profit_pct >= config.TRAIL_L5_TRIGGER_PCT:
            new_sl_price = context.entry_premium * (1 + config.TRAIL_L5_SL_PCT / 100)
            if context.sl_level < 5 and new_sl_price > context.current_sl:
                context.current_sl = new_sl_price
                context.sl_level = 5
                logger.info(f"SL Trailed to L5 (+{config.TRAIL_L5_SL_PCT}%) @ {context.current_sl:.2f}")

        elif profit_pct >= config.TRAIL_L4_TRIGGER_PCT:
            new_sl_price = context.entry_premium * (1 + config.TRAIL_L4_SL_PCT / 100)
            if context.sl_level < 4 and new_sl_price > context.current_sl:
                context.current_sl = new_sl_price
                context.sl_level = 4
                logger.info(f"SL Trailed to L4 (+{config.TRAIL_L4_SL_PCT}%) @ {context.current_sl:.2f}")

        elif profit_pct >= config.TRAIL_L3_TRIGGER_PCT:
            new_sl_price = context.entry_premium * (1 + config.TRAIL_L3_SL_PCT / 100)
            if context.sl_level < 3 and new_sl_price > context.current_sl:
                context.current_sl = new_sl_price
                context.sl_level = 3
                logger.info(f"SL Trailed to L3 (+{config.TRAIL_L3_SL_PCT}%) @ {context.current_sl:.2f}")

        elif profit_pct >= config.TRAIL_L2_TRIGGER_PCT:
            new_sl_price = context.entry_premium * (1 + config.TRAIL_L2_SL_PCT / 100)
            if context.sl_level < 2 and new_sl_price > context.current_sl:
                context.current_sl = new_sl_price
                context.sl_level = 2
                logger.info(f"SL Trailed to L2 (+{config.TRAIL_L2_SL_PCT}%) @ {context.current_sl:.2f}")

        elif profit_pct >= config.TRAIL_BREAKEVEN_TRIGGER_PCT:
            new_sl_price = context.entry_premium
            if context.sl_level < 1 and new_sl_price > context.current_sl:
                context.current_sl = new_sl_price
                context.sl_level = 1
                logger.info(f"SL Trailed to Breakeven @ {context.current_sl:.2f}")

        return False
