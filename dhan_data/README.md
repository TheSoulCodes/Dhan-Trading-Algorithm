# DhanHQ Data Module

A pure data ingestion layer for the DhanHQ v2 API. This module handles data fetching for Market Quotes, Live Market Feeds, Market Depth, and Option Chains using the official `dhanhq` Python SDK.

It is strictly focused on data acquisition and uses `Pydantic` for strict type enforcement and verbose variable names (e.g., `open_interest` instead of `oi`).

## Requirements
- Python 3.9+
- `dhanhq`
- `pydantic`
- `pydantic-settings`

## Configuration

The module uses Pydantic `BaseSettings`. You can provide credentials via a `.env` file or directly in the environment:

```env
DHAN_CLIENT_ID=your_client_id
DHAN_ACCESS_TOKEN=your_access_token
```

## Example Usage

### 1. REST API Data (Quotes, Depth, Option Chain)

```python
from dhan_data import DhanData

# Automatically loads credentials from .env
dhan = DhanData()

# Fetch Market Quote
quote = dhan.rest.get_market_quote(exchange_segment="NSE_EQ", security_id="11536")
print(f"LTP: {quote.last_traded_price}")

# Fetch Market Depth
depth = dhan.rest.get_market_depth(exchange_segment="NSE_EQ", security_id="11536")
for bid in depth.bid_depth:
    print(f"Bid Price: {bid.price}, Qty: {bid.quantity}")

# Fetch Option Chain
option_chain = dhan.rest.get_option_chain(
    underlying_security_id=13, # e.g., NIFTY
    underlying_exchange_segment="IDX_I",
    expiry="2024-10-31"
)
for key, entry in option_chain.items():
    print(f"Strike: {entry.strike_price}, Call/Put: {entry.option_type}, OI: {entry.open_interest}")
```

### 2. Live Market Feed (WebSocket)

```python
import time
from dhan_data import DhanData
from dhan_data.models import TickData

def on_tick(tick: TickData):
    print(f"Received tick for {tick.security_id}: LTP = {tick.last_traded_price}")

dhan = DhanData()

# Assign callbacks
dhan.feed.on_tick_callback = on_tick

# Define instruments to subscribe to
instruments = {
    "NSE_EQ": ["11536", "1333"]
}

# Connect and start the feed. 
# Note: connect() is blocking in DhanHQ SDK, so run it in a thread if needed.
# Subscription Code 15 = Ticker Data
try:
    dhan.feed.connect(instruments=instruments, subscription_code=15)
except KeyboardInterrupt:
    dhan.feed.disconnect()
```

## Architecture

- **`config.py`**: Configuration management using `pydantic-settings`.
- **`models/`**: Pydantic models mapping SDK responses to structured objects with verbose fields.
- **`fetchers/`**:
  - `rest_api.py`: Wraps `ticker_data`, `quote_data`, and `option_chain` endpoints.
  - `market_feed.py`: Wraps the `DhanFeed` WebSocket class and routes messages to standard callbacks.
