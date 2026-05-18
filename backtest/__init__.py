"""Backtesting harness for the Nifty scalping engine.

Replays historical OHLC bars through the same NiftyScalper engine used in
paper / live mode by swapping out the live data client and the wall clock
for a simulated feed and a SimulatedClock.
"""

from .client import BacktestClient
from .historical import HistoricalDataCache
from .instruments import ScripMaster
from .runner import BacktestRunner

__all__ = [
    "BacktestClient",
    "BacktestRunner",
    "HistoricalDataCache",
    "ScripMaster",
]
