import csv
import math
import os
import tempfile

import pytest

from backtest.metrics import compute_metrics


def write_trades(path: str, rows: list) -> None:
    header = [
        "entry_time", "exit_time", "timeframe_used", "strike",
        "entry_premium", "exit_premium", "sl_level_at_exit",
        "exit_reason", "vix_at_entry", "ema_used",
        "atm_premium_at_entry", "gross_pnl_rupees", "charges_rupees",
        "net_pnl_rupees", "pnl_pct",
    ]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow(r)


def row(exit_time: str, gross: float, charges: float):
    net = gross - charges
    return [
        "2026-05-15 09:30:00", exit_time, "5m", "NIFTY24500CE",
        "100", "120", 2, "target_30", "15", 18, "120",
        f"{gross}", f"{charges}", f"{net}", f"{(net/5000)*100:.2f}%",
    ]


class TestMetrics:
    def test_returns_none_for_missing_file(self):
        assert compute_metrics("/tmp/does-not-exist.csv") is None

    def test_returns_none_for_header_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.csv")
            write_trades(path, [])
            assert compute_metrics(path) is None

    def test_basic_three_winners(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.csv")
            write_trades(path, [
                row("2026-05-15 10:00:00", 1000, 100),
                row("2026-05-15 11:00:00", 500, 80),
                row("2026-05-16 10:00:00", 750, 90),
            ])
            m = compute_metrics(path)
        assert m.trades == 3
        assert m.wins == 3
        assert m.losses == 0
        assert m.win_rate_pct == 100.0
        assert m.gross_pnl == 2250.0
        assert m.charges == 270.0
        assert m.net_pnl == 1980.0
        assert m.profit_factor == math.inf

    def test_drawdown_and_profit_factor(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.csv")
            write_trades(path, [
                row("2026-05-15 10:00:00", 1000, 100),    # +900
                row("2026-05-15 11:00:00", -2000, 100),   # -2100
                row("2026-05-15 12:00:00", 500, 100),     # +400
            ])
            m = compute_metrics(path)
        assert m.trades == 3
        assert m.wins == 2
        assert m.losses == 1
        # Equity: 900, -1200, -800. Peak=900, trough=-1200. DD = 2100.
        assert m.max_drawdown == 2100.0
        # PF = 1300 / 2100 ≈ 0.619
        assert m.profit_factor == pytest.approx(1300 / 2100, abs=0.01)

    def test_sharpe_zero_when_only_one_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.csv")
            write_trades(path, [
                row("2026-05-15 10:00:00", 1000, 100),
                row("2026-05-15 11:00:00", 500, 50),
            ])
            m = compute_metrics(path)
        # std of a single-element list is 0 → sharpe = 0
        assert m.sharpe_daily == 0.0
