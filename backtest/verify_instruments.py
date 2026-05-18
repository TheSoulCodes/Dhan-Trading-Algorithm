"""CLI that resolves authoritative IDs from the Dhan scrip master.

Run once at setup time to confirm the placeholder values in
``strategy/config.py`` (VIX_SECURITY_ID, SPOT_SECURITY_ID_*) against the
live instrument master, and to surface real lot sizes for NIFTY and
SENSEX options.

Usage:
    python -m backtest.verify_instruments
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Optional

from backtest.instruments import ScripMaster

logger = logging.getLogger("backtest.verify_instruments")


def _find_index(master: ScripMaster, *needles: str) -> Optional[object]:
    needles = tuple(n.upper() for n in needles)
    for inst in master.all():
        if inst.instrument_type != "INDEX":
            continue
        haystack = f"{inst.underlying_symbol} {inst.trading_symbol}".upper()
        if all(n in haystack for n in needles):
            return inst
    return None


def _nearest_expiry(master: ScripMaster, underlying: str) -> Optional[date]:
    expiries = master.expiries_for(underlying)
    return expiries[0] if expiries else None


def _lot_size_for(master: ScripMaster, underlying: str) -> Optional[int]:
    expiry = _nearest_expiry(master, underlying)
    if expiry is None:
        return None
    # Look up any strike in the nearest expiry; lot size is uniform across strikes.
    bucket = master._option_index.get(underlying.upper(), {}).get(expiry, {}).get("CE", [])
    if not bucket:
        return None
    return bucket[0][1].lot_size


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    master = ScripMaster()
    master.load()

    print("=" * 60)
    print("Dhan Scrip Master Reconciliation")
    print("=" * 60)

    # --- Spot indices ---
    nifty = _find_index(master, "NIFTY", "50")
    if nifty is None:
        nifty = _find_index(master, "NIFTY")
    sensex = _find_index(master, "SENSEX")

    if nifty:
        print(f"NIFTY 50      → SPOT_SECURITY_ID_NIFTY  = {nifty.security_id!r}  "
              f"(symbol={nifty.trading_symbol!r}, segment={nifty.exchange_segment})")
    else:
        print("NIFTY 50      → NOT FOUND. Check your scrip-master download.")

    if sensex:
        print(f"SENSEX        → SPOT_SECURITY_ID_SENSEX = {sensex.security_id!r}  "
              f"(symbol={sensex.trading_symbol!r}, segment={sensex.exchange_segment})")
    else:
        print("SENSEX        → NOT FOUND.")

    # --- India VIX ---
    vix = _find_index(master, "INDIA", "VIX") or _find_index(master, "VIX")
    if vix:
        print(f"INDIA VIX     → VIX_SECURITY_ID         = {vix.security_id!r}  "
              f"(symbol={vix.trading_symbol!r}, segment={vix.exchange_segment})")
    else:
        print("INDIA VIX     → NOT FOUND. The placeholder in config.py is unverified.")

    # --- Lot sizes from nearest weekly expiry ---
    nifty_lot = _lot_size_for(master, "NIFTY")
    sensex_lot = _lot_size_for(master, "SENSEX")
    nearest_nifty_expiry = _nearest_expiry(master, "NIFTY")
    nearest_sensex_expiry = _nearest_expiry(master, "SENSEX")
    print()
    print(f"NIFTY lot size  : {nifty_lot}  (from nearest expiry {nearest_nifty_expiry})")
    print(f"SENSEX lot size : {sensex_lot}  (from nearest expiry {nearest_sensex_expiry})")

    print()
    print("Action items:")
    if nifty:
        print(f"  1. Set SPOT_SECURITY_ID_NIFTY  = {nifty.security_id!r}")
    if sensex:
        print(f"  2. Set SPOT_SECURITY_ID_SENSEX = {sensex.security_id!r}")
    if vix:
        print(f"  3. Set VIX_SECURITY_ID         = {vix.security_id!r}")
    if nifty_lot:
        print(f"  4. PaperTrader._lot_size NIFTY  → {nifty_lot}")
    if sensex_lot:
        print(f"  5. PaperTrader._lot_size SENSEX → {sensex_lot}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
