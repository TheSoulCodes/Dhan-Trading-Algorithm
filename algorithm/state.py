from enum import Enum
from dataclasses import dataclass
from typing import Optional

class AlgoState(Enum):
    WARMUP = "WARMUP"           # Waiting for enough historical/live candles to form EMAs
    SCANNING = "SCANNING"       # EMAs active, scanning for entry conditions
    ENTRY_WAIT = "ENTRY_WAIT"   # Conditions met, waiting for precise EMA touch
    IN_TRADE = "IN_TRADE"       # Position is open
    COOLDOWN = "COOLDOWN"       # Waiting N candles after an exit
    HALTED = "HALTED"           # Daily limit reached or outside trading hours

@dataclass
class TradeContext:
    entry_time: str
    strike: str                  # human-readable symbol, e.g. "NIFTY24DEC23500CE"
    option_security_id: str      # Dhan numeric security_id used on the tick feed
    option_exchange_segment: str # e.g. "NSE_FNO"
    option_type: str             # "CE" or "PE"
    timeframe_used: str
    entry_premium: float
    atm_premium_at_entry: float
    vix_at_entry: float
    ema_used: int

    # Live tracking fields
    current_sl: float
    sl_level: int = 0
    max_profit_pct: float = 0.0
    
    def get_profit_pct(self, current_premium: float) -> float:
        """Returns the current profit percentage relative to entry."""
        if self.entry_premium <= 0:
            return 0.0
        return ((current_premium - self.entry_premium) / self.entry_premium) * 100
