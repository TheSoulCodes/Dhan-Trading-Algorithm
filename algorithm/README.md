# Algo-Trade-V3: Nifty Scalping Algorithm

This directory contains the core algorithmic trading engine (`NiftyScalper`). It implements a highly sophisticated, state-machine-driven options scalping strategy primarily targeting the Nifty & Sensex indexes, consuming live WebSocket data via the `dhan_data` integration module.

## 🏗️ High-Level Architecture

The platform strictly decouples the **Data Acquisition Layer** from the **Business Logic Layer**. The algorithm knows nothing about REST HTTP requests or WebSocket byte unpacking. It simply consumes clean Pydantic `TickData` objects and executes strategy rules.

### The Pipeline
1. **Data Ingestion** (`dhan_data/`): Connects to DhanHQ WebSocket, receives high-speed binary packets, unpacks them using the SDK, and outputs validated `TickData` Python objects.
2. **Candle Aggregation** (`algorithm/data_manager.py`): Captures the live tick stream and rolls it into structurally sound 1m, 3m, 5m, and 15m `Candle` objects.
3. **Indicator Calculation** (`algorithm/indicators.py`): Calculates EMAs, Choppiness limits, and Premium Velocity purely on *closed* candles to prevent repainting and live-candle false triggers.
4. **State Engine** (`algorithm/core.py`): The brain of the algorithm. Evaluates signals based on the VIX, current timeframes, and option premiums.
5. **Execution & Logging** (`algorithm/execution.py`): Simulates trades (in Paper Mode) and manages the complex trailing Stop-Loss ladder logic, finally logging completed trades to `trades.csv`.

---

## 📂 Module Breakdown

### 1. `core.py`
The orchestrator. It initializes the `NiftyScalper` class which governs the algorithm's lifecycle using a strict State Machine:
- `WARMUP`: Waits for historical data to fill the EMA lookback periods.
- `SCANNING`: Analyzes closed candles for the 9/18 EMA touch setup.
- `IN_TRADE`: Manages an open position, handing off live ticks to the execution module to monitor the trailing SL.
- `COOLDOWN`: Enforces a mandatory waiting period after an exit before taking new trades.
- `HALTED`: Triggered if the daily loss limit (e.g., 20% of capital) is breached or market hours close.

### 2. `data_manager.py`
The most critical latency-sensitive component. 
- **Historical Fetch**: On startup, it reaches back to Dhan's REST APIs to pull the latest 1-minute historical data to immediately "warm up" the EMA calculations.
- **Tick Aggregation**: Real-time ticks are grouped into time boundaries. Once a minute boundary crosses, the candle is "closed", stored in a rolling buffer (to prevent memory leaks), and an `on_candle_closed` event is fired to the core engine.

### 3. `indicators.py`
A lightweight math module independent of heavy libraries (like Pandas) to ensure ultra-fast execution speeds.
- Computes standard Exponential Moving Averages (EMA).
- Evaluates the "Choppy Market Filter" ensuring premium compression ranges are sufficient before trading.
- Determines the "9 EMA Separation Filter" to validate high-momentum trend follow setups.

### 4. `state.py`
Data classes and Enums holding the strict definitions of states and the `TradeContext` which safely stores entry time, entry premium, VIX levels, and current Trailing Stop-Loss thresholds for active trades.

### 5. `execution.py`
Currently implemented as a `PaperTrader`. 
- **Trailing SL Ladder**: Continuously evaluates the active trade's profit %. When profit hits defined milestones (e.g., 6%, 10%, 30%), the stop-loss is rigidly upgraded and locked in to protect capital.
- **CSV Logging**: Writes a completely exhaustive log of every transaction to `trades.csv` for post-market backtesting and analysis.

---

## ⚙️ Configuration & Strategy Rules

The operational parameters of the algorithm are completely abstracted out into the `strategy/config.py` file. **You should never hardcode values in the `algorithm/` scripts.**

To modify the strategy parameters (e.g., modifying the Trailing SL trigger percentages, EMA lookbacks, or daily loss limits), edit `strategy/config.py`.

---

## 🚀 Usage

### Prerequisites
1. Ensure your API credentials are set in the `.env` file at the root of the project:
   ```env
   DHAN_CLIENT_ID="your_client_id"
   DHAN_ACCESS_TOKEN="your_access_token"
   ```
2. By default, **`PAPER_MODE = True`** in `config.py`. Do not change this to `False` until you are ready for live capital deployment and the live order execution code is fully implemented!

### Starting the Engine
Run the core orchestrator script from the root of your project:

```powershell
# 1. Activate the virtual environment
.\venv\Scripts\activate

# 2. Run the algorithmic engine
python algorithm/core.py
```

### Monitoring
- The terminal will actively output state changes (`WARMUP -> SCANNING -> IN_TRADE`).
- All executed paper trades will be appended to `trades.csv` in the root directory. You can open this file in Excel to review the algorithm's performance and exact exit reasons.
