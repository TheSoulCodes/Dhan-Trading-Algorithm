"""CLI for backtesting the Nifty scalper strategy on historical Dhan data.

Example:
    python backtest_main.py --from 2026-03-01 --to 2026-04-15

Requires DHAN_CLIENT_ID and DHAN_ACCESS_TOKEN in your environment / .env so
that the SDK can fetch historical bars for the date range.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, datetime

from dhan_data import DhanData, configure_logging

from backtest import BacktestRunner


def _parse_date(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Backtest the Nifty scalping strategy.")
    parser.add_argument("--from", dest="from_date", required=True, type=_parse_date,
                        help="Start date (inclusive), YYYY-MM-DD")
    parser.add_argument("--to", dest="to_date", required=True, type=_parse_date,
                        help="End date (inclusive), YYYY-MM-DD")
    parser.add_argument("--log-file", default="backtest_trades.csv",
                        help="CSV file to write trades into (default: backtest_trades.csv)")
    parser.add_argument("--underlying", default="NIFTY",
                        help="Underlying symbol (default: NIFTY)")
    parser.add_argument("--verbose", "-v", action="store_true",
                        help="Enable DEBUG logging")
    args = parser.parse_args(argv)

    configure_logging(level=logging.DEBUG if args.verbose else logging.INFO)
    logging.getLogger("backtest").setLevel(logging.DEBUG if args.verbose else logging.INFO)
    logging.getLogger("algorithm").setLevel(logging.INFO)

    if args.to_date < args.from_date:
        print("--to must be on or after --from", file=sys.stderr)
        return 2

    dhan = DhanData()
    runner = BacktestRunner(
        dhan=dhan,
        from_date=args.from_date,
        to_date=args.to_date,
        log_file=args.log_file,
        underlying=args.underlying,
    )
    summary = runner.run()
    report = summary.pop("metrics_report", None)
    print("\n=== Backtest summary ===")
    for k, v in summary.items():
        print(f"{k}: {v}")
    if report:
        print("\n--- Performance metrics ---")
        print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
