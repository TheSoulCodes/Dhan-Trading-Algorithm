import os
import threading
import time
from dhan_data import DhanData
from dhan_data.models import TickData
from dhan_data.exceptions import DhanDataError

# Setup dummy credentials for testing (if not in .env)
# os.environ.setdefault("DHAN_CLIENT_ID", "DUMMY_CLIENT_ID")
# os.environ.setdefault("DHAN_ACCESS_TOKEN", "DUMMY_ACCESS_TOKEN")

def run_rest_examples(dhan: DhanData):
    print("--- REST API Examples ---")
    try:
        # Note: These will fail if dummy credentials are used against the real Dhan API.
        
        print("1. Fetching Market Quote...")
        quote = dhan.rest.get_market_quote("NSE_EQ", "11536") # TCS
        print(f"Quote Result: LTP={quote.last_traded_price}, OI={quote.open_interest}")

        print("\n2. Fetching Market Depth...")
        depth = dhan.rest.get_market_depth("NSE_EQ", "11536")
        print(f"Depth Bids count: {len(depth.bid_depth)}")
        if depth.bid_depth:
            print(f"Top Bid: Price={depth.bid_depth[0].price}, Qty={depth.bid_depth[0].quantity}")

        print("\n3. Fetching Option Chain...")
        # 13 is NIFTY index ID, IDX_I is index segment
        chain = dhan.rest.get_option_chain(13, "IDX_I", "2024-10-31")
        print(f"Option Chain items count: {len(chain)}")
        
    except DhanDataError as e:
        print(f"API Error (Expected if using dummy credentials): {e}")
    except Exception as e:
        print(f"Unexpected Error: {e}")

def run_websocket_example(dhan: DhanData):
    print("\n--- WebSocket Feed Example ---")
    
    def on_tick(tick: TickData):
        print(f"[WS] Tick for {tick.security_id}: LTP={tick.last_traded_price}")

    def on_connect():
        print("[WS] Connected!")

    def on_disconnect():
        print("[WS] Disconnected!")

    dhan.feed.on_tick_callback = on_tick
    dhan.feed.on_connect_callback = on_connect
    dhan.feed.on_disconnect_callback = on_disconnect

    instruments = {"NSE_EQ": ["11536"]}
    
    # Run the blocking feed loop in a thread
    def start_feed():
        try:
            print("Starting feed...")
            # 15 = Ticker Data
            dhan.feed.connect(instruments, 15)
        except Exception as e:
            print(f"[WS] Failed to connect (Expected if using dummy credentials): {e}")

    thread = threading.Thread(target=start_feed, daemon=True)
    thread.start()
    
    print("Main thread sleeping for 5 seconds...")
    time.sleep(5)
    
    dhan.feed.disconnect()
    print("Feed stopped.")

if __name__ == "__main__":
    # Initialize the client module
    print("Initializing DhanData Module...")
    try:
        dhan = DhanData()
        
        run_rest_examples(dhan)
        run_websocket_example(dhan)
    except Exception as e:
        print(f"Failed to initialize: {e}")
