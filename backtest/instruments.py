"""Dhan Scrip Master loader.

Downloads (and caches on disk) the compact API scrip master CSV and provides
lookups for option contracts by (underlying, expiry, strike, option_type).

Columns (from https://images.dhan.co/api-data/api-scrip-master.csv):
    SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,
    SEM_EXPIRY_CODE,SEM_TRADING_SYMBOL,SEM_LOT_UNITS,SEM_CUSTOM_SYMBOL,
    SEM_EXPIRY_DATE,SEM_STRIKE_PRICE,SEM_OPTION_TYPE,SEM_TICK_SIZE,
    SEM_EXPIRY_FLAG,SEM_EXCH_INSTRUMENT_TYPE,SEM_SERIES,SM_SYMBOL_NAME
"""

from __future__ import annotations

import csv
import logging
import os
import time
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime
from typing import Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger("backtest.instruments")

SCRIP_MASTER_URL = "https://images.dhan.co/api-data/api-scrip-master.csv"
_DEFAULT_CACHE_PATH = os.path.join(".cache", "scrip_master.csv")
# Re-download if the cached file is older than this (seconds).
_CACHE_MAX_AGE_SEC = 24 * 3600

# Dhan exchange-segment codes — instrument-side strings → segment label used
# elsewhere in this codebase (e.g. by DhanMarketFeed and the option chain API).
_SEGMENT_TO_LABEL = {
    ("NSE", "D"): "NSE_FNO",
    ("BSE", "D"): "BSE_FNO",
    ("NSE", "E"): "NSE_EQ",
    ("BSE", "E"): "BSE_EQ",
    ("NSE", "I"): "IDX_I",
    ("BSE", "I"): "IDX_I",
    ("MCX", "M"): "MCX_COMM",
}


@dataclass(frozen=True)
class Instrument:
    security_id: str
    exchange_segment: str        # NSE_FNO / NSE_EQ / IDX_I / ...
    trading_symbol: str          # SEM_TRADING_SYMBOL
    instrument_type: str         # OPTIDX / FUTIDX / INDEX / EQUITY / ...
    underlying_symbol: str       # SM_SYMBOL_NAME
    expiry_date: Optional[date]  # parsed from SEM_EXPIRY_DATE
    strike_price: Optional[float]
    option_type: Optional[str]   # "CE" / "PE" / None
    lot_size: int

    def is_option(self) -> bool:
        return self.instrument_type in {"OPTIDX", "OPTSTK", "OPTFUT", "OPTCUR"}


class ScripMaster:
    """In-memory index of the Dhan scrip master, keyed for fast option lookups."""

    def __init__(self, cache_path: str = _DEFAULT_CACHE_PATH):
        self.cache_path = cache_path
        self._all: List[Instrument] = []
        # underlying → expiry → option_type → sorted list of (strike, Instrument)
        self._option_index: Dict[str, Dict[date, Dict[str, List[Tuple[float, Instrument]]]]] = {}
        # underlying → first matching INDEX instrument
        self._index_by_underlying: Dict[str, Instrument] = {}
        self._loaded = False

    # ------------------------------------------------------------------ loading

    def load(self, force_refresh: bool = False) -> None:
        if self._loaded and not force_refresh:
            return
        self._ensure_cached(force_refresh=force_refresh)
        self._all = []
        self._option_index = {}
        self._index_by_underlying = {}

        with open(self.cache_path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                inst = _row_to_instrument(row)
                if inst is None:
                    continue
                self._all.append(inst)
                if inst.is_option() and inst.expiry_date and inst.strike_price and inst.option_type:
                    self._option_index.setdefault(inst.underlying_symbol, {}) \
                        .setdefault(inst.expiry_date, {}) \
                        .setdefault(inst.option_type, []) \
                        .append((inst.strike_price, inst))
                elif inst.instrument_type == "INDEX":
                    self._index_by_underlying.setdefault(inst.underlying_symbol, inst)

        # Sort option strike lists once for binary-search-friendly lookups.
        for by_expiry in self._option_index.values():
            for by_type in by_expiry.values():
                for opt_type in by_type:
                    by_type[opt_type].sort(key=lambda row: row[0])
        self._loaded = True
        logger.info(f"ScripMaster loaded: {len(self._all)} instruments.")

    def _ensure_cached(self, force_refresh: bool) -> None:
        os.makedirs(os.path.dirname(self.cache_path) or ".", exist_ok=True)
        if (
            not force_refresh
            and os.path.exists(self.cache_path)
            and (time.time() - os.path.getmtime(self.cache_path)) < _CACHE_MAX_AGE_SEC
        ):
            return
        logger.info(f"Downloading scrip master from {SCRIP_MASTER_URL} ...")
        tmp = self.cache_path + ".tmp"
        with urllib.request.urlopen(SCRIP_MASTER_URL, timeout=60) as resp, open(tmp, "wb") as out:
            out.write(resp.read())
        os.replace(tmp, self.cache_path)

    # ------------------------------------------------------------------ lookups

    def lookup_option(
        self,
        underlying: str,
        expiry: date,
        strike: float,
        option_type: str,
    ) -> Optional[Instrument]:
        self.load()
        try:
            bucket = self._option_index[underlying.upper()][expiry][option_type.upper()]
        except KeyError:
            return None
        # Exact match first; tolerate float rounding by a tiny epsilon.
        for s, inst in bucket:
            if abs(s - strike) < 0.01:
                return inst
        return None

    def expiries_for(self, underlying: str) -> List[date]:
        self.load()
        return sorted(self._option_index.get(underlying.upper(), {}).keys())

    def index_instrument(self, underlying: str) -> Optional[Instrument]:
        self.load()
        return self._index_by_underlying.get(underlying.upper())

    def all(self) -> Iterable[Instrument]:
        self.load()
        return iter(self._all)


# ---------------------------------------------------------------------- helpers


def _row_to_instrument(row: Dict[str, str]) -> Optional[Instrument]:
    try:
        sec_id = (row.get("SEM_SMST_SECURITY_ID") or "").strip()
        if not sec_id:
            return None
        exch = (row.get("SEM_EXM_EXCH_ID") or "").strip().upper()
        seg = (row.get("SEM_SEGMENT") or "").strip().upper()
        seg_label = _SEGMENT_TO_LABEL.get((exch, seg))
        if seg_label is None:
            return None

        instrument_type = (
            row.get("SEM_EXCH_INSTRUMENT_TYPE")
            or row.get("SEM_INSTRUMENT_NAME")
            or ""
        ).strip().upper()
        underlying = (row.get("SM_SYMBOL_NAME") or "").strip().upper()
        trading_symbol = (row.get("SEM_TRADING_SYMBOL") or "").strip()

        expiry_raw = (row.get("SEM_EXPIRY_DATE") or "").strip()
        expiry: Optional[date] = None
        if expiry_raw and expiry_raw not in {"0", "0000-00-00", "0000-00-00 00:00:00"}:
            try:
                expiry = datetime.strptime(expiry_raw[:10], "%Y-%m-%d").date()
            except ValueError:
                expiry = None

        strike_raw = (row.get("SEM_STRIKE_PRICE") or "").strip()
        try:
            strike: Optional[float] = float(strike_raw) if strike_raw else None
        except ValueError:
            strike = None
        if strike is not None and strike < 0:
            strike = None  # sentinel rows use -0.01

        option_type = (row.get("SEM_OPTION_TYPE") or "").strip().upper()
        if option_type not in {"CE", "PE"}:
            option_type = None  # XX or blank for non-options

        lot_raw = (row.get("SEM_LOT_UNITS") or "").strip()
        try:
            lot_size = int(float(lot_raw)) if lot_raw else 0
        except ValueError:
            lot_size = 0

        return Instrument(
            security_id=sec_id,
            exchange_segment=seg_label,
            trading_symbol=trading_symbol,
            instrument_type=instrument_type,
            underlying_symbol=underlying,
            expiry_date=expiry,
            strike_price=strike,
            option_type=option_type,
            lot_size=lot_size,
        )
    except Exception:
        logger.debug("Failed to parse scrip master row: %s", row, exc_info=True)
        return None
