from typing import List, Optional

def calculate_ema(prices: List[float], period: int) -> Optional[float]:
    """
    Calculates the Exponential Moving Average for the given period.
    Returns None if there are not enough prices.
    """
    if not prices or len(prices) < period:
        return None
        
    multiplier = 2 / (period + 1)
    
    # Simple moving average for the initial value
    ema = sum(prices[:period]) / period
    
    # Calculate EMA for the rest of the prices
    for price in prices[period:]:
        ema = (price - ema) * multiplier + ema
        
    return ema

def calculate_9_ema_separation(ema9: float, recent_lows: List[float]) -> float:
    """
    Calculates separation of 9 EMA from recent lows.
    Formula: (ema9_value - min(last_5_candle_lows)) / ema9_value * 100
    """
    if not recent_lows:
        return 0.0
    min_low = min(recent_lows)
    return ((ema9 - min_low) / ema9) * 100

def check_choppy_market(highs: List[float], lows: List[float], closes: List[float], min_range_pct: float) -> bool:
    """
    Returns True if the market is choppy (premium range is < min_range_pct).
    Formula: (max_premium - min_premium) / avg_premium across last N candles.
    """
    if not highs or not lows or not closes:
        return True
        
    max_premium = max(highs)
    min_premium = min(lows)
    avg_premium = sum(closes) / len(closes)
    
    if avg_premium == 0:
        return True
        
    range_pct = ((max_premium - min_premium) / avg_premium) * 100
    return range_pct < min_range_pct

def calculate_velocity_pct(closes: List[float], lookback: int) -> float:
    """
    Calculates the percentage change across the last `lookback` closed candles.
    """
    if len(closes) < lookback + 1:
        return 0.0
        
    current = closes[-1]
    past = closes[-(lookback + 1)]
    
    if past == 0:
        return 0.0
        
    return abs(((current - past) / past) * 100)

def determine_timeframe(velocity_pct: float, vix_change_pct: float, config) -> str:
    """
    Determines the timeframe based on premium velocity and VIX direction.
    """
    # Base velocity score
    if velocity_pct > config.VELOCITY_FAST_PCT:
        base_tf = config.TF_FAST
    elif velocity_pct > config.VELOCITY_MODERATE_PCT:
        base_tf = config.TF_MODERATE
    else:
        base_tf = config.TF_SLOW
        
    # VIX modifier
    if vix_change_pct >= config.VIX_ACTIVATION_PCT:
        # High volatility -> faster TF. Upgrade if moderate, stay if fast
        if base_tf == config.TF_MODERATE:
            return config.TF_FAST
        return base_tf
    elif vix_change_pct <= -config.VIX_ACTIVATION_PCT:
        # Low volatility -> slower TF. Downgrade if moderate, stay if slow
        if base_tf == config.TF_MODERATE:
            return config.TF_SLOW
        return base_tf
    
    return base_tf

def determine_strike_selection(vix_change_pct: float, is_expiry_day: bool, config) -> int:
    """
    Returns how many strikes OTM to select based on the day type and VIX.
    """
    if is_expiry_day:
        return config.EXPIRY_DAY_STRIKE_OTM
        
    if vix_change_pct >= config.VIX_HIGH_VOL_PCT:
        return config.NORMAL_DAY_STRIKE_OTM_VERY_HIGH_VIX
    elif vix_change_pct >= config.VIX_ACTIVATION_PCT:
        return config.NORMAL_DAY_STRIKE_OTM_HIGH_VIX
    else:
        return config.NORMAL_DAY_STRIKE_OTM_DEFAULT
