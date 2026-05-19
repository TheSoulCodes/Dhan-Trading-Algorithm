from enum import Enum
from dataclasses import dataclass, field
from typing import Optional


class AlgoState(Enum):
    WARMUP = "WARMUP"           # Waiting for enough historical/live candles to form EMAs
    SCANNING = "SCANNING"       # EMAs active, scanning for entry conditions
    ENTRY_WAIT = "ENTRY_WAIT"   # Conditions met, waiting for precise EMA touch
    IN_TRADE = "IN_TRADE"       # Position is open
    COOLDOWN = "COOLDOWN"       # Waiting after an exit
    HALTED = "HALTED"           # Daily limit reached or outside trading hours


@dataclass
class TradeContext:
    entry_time: str
    strike: str                  # human-readable symbol, e.g. "NIFTY24DEC23500CE"
    option_security_id: str      # Dhan numeric security_id used on the tick feed
    option_exchange_segment: str # e.g. "NSE_FNO"
    option_type: str             # "CE" or "PE"
    timeframe_used: str          # human label e.g. "5m"
    timeframe_min: int           # parsed integer minutes (1, 3, or 5)
    entry_premium: float
    atm_premium_at_entry: float
    vix_at_entry: float
    ema_used: int
    lots: int                    # lot count (qty = lots × lot_size_of_instrument)
    atm_side_security_id: str    # ATM CE if bullish trade, ATM PE if bearish

    # Live tracking fields populated as the trade runs.
    current_sl: float = 0.0
    sl_level: int = 0
    max_profit_pct: float = 0.0
    current_atm_premium: float = 0.0
    entry_unix_ts: Optional[float] = None  # for max-hold check
    last_atm_close: Optional[float] = None  # last *closed-candle* ATM premium (for P1 exit)

    def get_profit_pct(self, current_premium: float) -> float:
        """Returns the current profit percentage relative to entry."""
        if self.entry_premium <= 0:
            return 0.0
        return ((current_premium - self.entry_premium) / self.entry_premium) * 100

    def delta_exit_ratio(self, current_otm: float, current_atm: float) -> Optional[float]:
        """OTM_gain ÷ ATM_drop. Returns None when ATM hasn't dropped (i.e.
        the trade is moving the wrong way for this exit to apply)."""
        atm_drop = self.atm_premium_at_entry - current_atm
        if atm_drop <= 0:
            return None
        otm_gain = current_otm - self.entry_premium
        return otm_gain / atm_drop
