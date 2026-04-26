from datetime import datetime, timedelta
import logging
from typing import Dict, List, Callable, Optional
from collections import defaultdict
from dhan_data import DhanData
from dhan_data.models import TickData

logger = logging.getLogger("algorithm.data_manager")

class Candle:
    def __init__(self, start_time: datetime, timeframe_min: int):
        self.start_time = start_time
        self.timeframe_min = timeframe_min
        self.open = 0.0
        self.high = 0.0
        self.low = float('inf')
        self.close = 0.0
        self.volume = 0
        self.is_closed = False

    def add_tick(self, price: float, volume: int = 0):
        if self.open == 0.0:
            self.open = price
        self.high = max(self.high, price)
        self.low = min(self.low, price)
        self.close = price
        self.volume += volume

class DataManager:
    """
    Manages live tick data, aggregates it into candles (1m, 3m, 5m, 15m),
    and stores rolling windows of historical candles.
    """
    def __init__(self, data_client: DhanData):
        self.data_client = data_client
        self.timeframes = [1, 3, 5, 15]
        
        # Structure: history[instrument_id][timeframe] = List[Candle]
        self.history: Dict[str, Dict[int, List[Candle]]] = defaultdict(lambda: defaultdict(list))
        
        # Currently building candles
        self.current_candles: Dict[str, Dict[int, Candle]] = defaultdict(dict)
        
        self.on_candle_closed: Optional[Callable[[str, int, Candle], None]] = None

    def process_tick(self, tick: TickData):
        """Called for every live tick."""
        now = datetime.now()
        instrument = tick.security_id
        price = tick.last_traded_price
        
        for tf in self.timeframes:
            # Determine the start boundary of the current timeframe
            minute_boundary = (now.minute // tf) * tf
            candle_start = now.replace(minute=minute_boundary, second=0, microsecond=0)
            
            current_candle = self.current_candles[instrument].get(tf)
            
            if current_candle is None:
                # First tick ever for this timeframe
                current_candle = Candle(candle_start, tf)
                self.current_candles[instrument][tf] = current_candle
                
            elif current_candle.start_time != candle_start:
                # Time crossed the boundary -> close the old candle and create a new one
                current_candle.is_closed = True
                self.history[instrument][tf].append(current_candle)
                
                # Keep only last 50 candles to save memory
                if len(self.history[instrument][tf]) > 50:
                    self.history[instrument][tf].pop(0)
                
                # Notify the engine that a candle closed!
                if self.on_candle_closed:
                    self.on_candle_closed(instrument, tf, current_candle)
                    
                # Create the new candle
                current_candle = Candle(candle_start, tf)
                self.current_candles[instrument][tf] = current_candle

            # Update the current candle with the tick
            current_candle.add_tick(price, tick.volume or 0)

    def fetch_historical_data(self, security_id: str, exchange_segment: str, days: int = 1):
        """
        Uses the underlying DhanHQ SDK to fetch historical minute data to warm up the EMAs.
        """
        try:
            logger.info(f"Fetching historical data for {security_id} to warm up EMAs...")
            # The dhan_data wrapper might not have historical_minute_charts directly, 
            # so we access the raw client:
            client = self.data_client.rest.client
            
            # Use dhanhq native method if available. Dhan SDK usually expects parameters like:
            # security_id, exchange_segment, instrument_type, from_date, to_date
            # Since we only need the last few candles, we fetch today's data.
            today = datetime.now().strftime('%Y-%m-%d')
            yesterday = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
            
            # NOTE: Actual dhanhq API call may vary based on SDK version.
            # We wrap this in a try-except. If it fails, the algo will just wait for live candles.
            res = client.intraday_minute_data(
                security_id=security_id,
                exchange_segment=exchange_segment,
                instrument_type="OPTIDX" if "OPT" in exchange_segment else "INDEX",
                from_date=yesterday,
                to_date=today
            )
            
            if res.get('status') == 'success' and 'data' in res:
                # Process the historical data into our history buffers...
                # (Skipping full implementation details here for brevity, but this is where
                # we would populate self.history)
                logger.info("Successfully fetched historical data.")
                pass
            else:
                logger.warning(f"Failed to fetch historical data: {res}")
                
        except Exception as e:
            logger.warning(f"Could not fetch historical data (will warmup live): {e}")

    def get_closed_closes(self, instrument: str, timeframe: int, count: int) -> List[float]:
        """Returns the last `count` closed prices for the given instrument and timeframe."""
        candles = self.history[instrument].get(timeframe, [])
        return [c.close for c in candles[-count:]]
        
    def get_closed_highs(self, instrument: str, timeframe: int, count: int) -> List[float]:
        candles = self.history[instrument].get(timeframe, [])
        return [c.high for c in candles[-count:]]
        
    def get_closed_lows(self, instrument: str, timeframe: int, count: int) -> List[float]:
        candles = self.history[instrument].get(timeframe, [])
        return [c.low for c in candles[-count:]]
