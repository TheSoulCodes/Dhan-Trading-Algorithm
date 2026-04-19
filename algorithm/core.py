import time
import logging
from typing import Dict, List
from dhan_data import DhanData
from dhan_data.models import TickData

# We'll set up a logger specific to the algorithm module
logger = logging.getLogger("algorithm")
logger.setLevel(logging.INFO)
if not logger.hasHandlers():
    handler = logging.StreamHandler()
    formatter = logging.Formatter('%(asctime)s - ALGO - %(levelname)s - %(message)s')
    handler.setFormatter(formatter)
    logger.addHandler(handler)

class MarketDataLoggerAlgorithm:
    """
    A basic algorithm structure that consumes data from the dhan_data module
    and simply logs the incoming market data to the console.
    """
    def __init__(self, data_client: DhanData):
        self.data = data_client
        self.is_running = False

    def on_tick(self, tick: TickData):
        """
        This is the main event handler where the trading logic will eventually go.
        For now, it just logs the raw tick data.
        """
        logger.info(f"Market Update => Instrument: {tick.security_id} | LTP: {tick.last_traded_price} | Volume: {tick.volume} | OI: {tick.oi}")
        
        # TODO: Add signal generation and order execution logic here!

    def start(self, instruments_to_track: Dict[str, List[str]]):
        """
        Starts the algorithm by connecting the data stream.
        """
        logger.info("Starting Market Data Logger Algorithm...")
        
        # Route the incoming data to our algorithm's logic
        self.data.feed.on_tick_callback = self.on_tick
        
        # Set up connection hooks
        self.data.feed.on_connect_callback = lambda: logger.info("Algorithm successfully connected to live market feed!")
        self.data.feed.on_disconnect_callback = lambda: logger.warning("Algorithm disconnected from live market feed.")
        
        self.is_running = True
        
        try:
            # Connect the feed in the background (subscription code 15 = Ticker Data)
            self.data.feed.connect(instruments=instruments_to_track, subscription_code=15)
            
            # Keep the main thread alive while the algorithm runs
            while self.is_running:
                time.sleep(1)
                
        except KeyboardInterrupt:
            logger.info("Keyboard interrupt detected. Shutting down algorithm...")
        finally:
            self.stop()

    def stop(self):
        """Gracefully stops the algorithm and disconnects data feeds."""
        self.is_running = False
        self.data.feed.disconnect()
        logger.info("Algorithm stopped safely.")

if __name__ == "__main__":
    # Example runner for the algorithm
    try:
        # 1. Initialize the pure data layer
        dhan_client = DhanData()
        
        # 2. Pass it into our algorithm
        algo = MarketDataLoggerAlgorithm(data_client=dhan_client)
        
        # 3. Define the universe of stocks/options we want to trade
        # 11536 is TCS on NSE
        universe = {
            "NSE_EQ": ["11536"]
        }
        
        # 4. Run the algo!
        algo.start(instruments_to_track=universe)
        
    except Exception as e:
        logger.error(f"Failed to start algorithm: {e}")
