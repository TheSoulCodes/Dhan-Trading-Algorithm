"""Standard backtest performance metrics.

Parses the trade log CSV produced by ``PaperTrader`` and reports the
metrics traders actually look at: total/net PnL, win rate, profit factor,
average win/loss, max drawdown, Sharpe (daily), expectancy.

All metrics computed from net (post-cost) PnL. The Sharpe annualisation
factor assumes ~252 trading days; override via ``annualisation_factor`` if
you're trading a non-equity calendar.
"""

from __future__ import annotations

import csv
import math
import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional


@dataclass
class Metrics:
    trades: int
    wins: int
    losses: int
    win_rate_pct: float
    gross_pnl: float
    charges: float
    net_pnl: float
    avg_win: float
    avg_loss: float
    profit_factor: float    # gross profit / gross loss; inf if no losses
    expectancy: float       # avg net PnL per trade
    max_drawdown: float     # in rupees, peak-to-trough on equity curve
    max_drawdown_pct: float
    sharpe_daily: float     # daily-bucket sharpe, unannualised
    sharpe_annual: float    # multiplied by sqrt(annualisation_factor)
    best_day: float
    worst_day: float

    def as_dict(self) -> Dict[str, float]:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


def compute_metrics(
    trade_log_path: str,
    annualisation_factor: float = 252.0,
) -> Optional[Metrics]:
    """Return Metrics computed from a trades CSV, or None if the file is empty."""
    if not os.path.exists(trade_log_path):
        return None
    with open(trade_log_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return None

    # Trades CSV from PaperTrader. Older logs may not have the cost columns;
    # we degrade gracefully by treating gross == net.
    net_pnls: List[float] = []
    gross = 0.0
    charges = 0.0
    daily_pnl: Dict[str, float] = defaultdict(float)

    for row in rows:
        gross_v = _to_float(row.get("gross_pnl_rupees") or row.get("pnl_rupees") or 0)
        charges_v = _to_float(row.get("charges_rupees") or 0)
        net_v = _to_float(row.get("net_pnl_rupees") or row.get("pnl_rupees") or 0)
        if "net_pnl_rupees" not in row and "charges_rupees" not in row:
            charges_v = 0.0
            net_v = gross_v
        net_pnls.append(net_v)
        gross += gross_v
        charges += charges_v

        exit_time = row.get("exit_time") or ""
        try:
            day = datetime.strptime(exit_time, "%Y-%m-%d %H:%M:%S").date().isoformat()
        except ValueError:
            day = exit_time[:10] or "unknown"
        daily_pnl[day] += net_v

    wins = sum(1 for x in net_pnls if x >= 0)
    losses = len(net_pnls) - wins
    win_amounts = [x for x in net_pnls if x >= 0]
    loss_amounts = [-x for x in net_pnls if x < 0]
    avg_win = (sum(win_amounts) / wins) if wins else 0.0
    avg_loss = (sum(loss_amounts) / losses) if losses else 0.0
    gross_profit = sum(win_amounts)
    gross_loss = sum(loss_amounts)
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else math.inf
    net_total = sum(net_pnls)
    expectancy = net_total / len(net_pnls)

    # Equity curve in rupees, then drawdown.
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    max_dd_pct = 0.0
    for pnl in net_pnls:
        equity += pnl
        peak = max(peak, equity)
        dd = peak - equity
        if dd > max_dd:
            max_dd = dd
            max_dd_pct = (dd / peak) * 100.0 if peak > 0 else 0.0

    daily_values = list(daily_pnl.values())
    mean_d = sum(daily_values) / len(daily_values) if daily_values else 0.0
    if len(daily_values) > 1:
        var = sum((x - mean_d) ** 2 for x in daily_values) / (len(daily_values) - 1)
        std_d = math.sqrt(var)
    else:
        std_d = 0.0
    sharpe_d = (mean_d / std_d) if std_d > 0 else 0.0
    sharpe_annual = sharpe_d * math.sqrt(annualisation_factor)

    return Metrics(
        trades=len(net_pnls),
        wins=wins,
        losses=losses,
        win_rate_pct=(wins / len(net_pnls)) * 100.0,
        gross_pnl=round(gross, 2),
        charges=round(charges, 2),
        net_pnl=round(net_total, 2),
        avg_win=round(avg_win, 2),
        avg_loss=round(avg_loss, 2),
        profit_factor=round(profit_factor, 3) if math.isfinite(profit_factor) else profit_factor,
        expectancy=round(expectancy, 2),
        max_drawdown=round(max_dd, 2),
        max_drawdown_pct=round(max_dd_pct, 2),
        sharpe_daily=round(sharpe_d, 3),
        sharpe_annual=round(sharpe_annual, 3),
        best_day=round(max(daily_values) if daily_values else 0.0, 2),
        worst_day=round(min(daily_values) if daily_values else 0.0, 2),
    )


def _to_float(s) -> float:
    try:
        return float(str(s).rstrip("%"))
    except (TypeError, ValueError):
        return 0.0


def format_report(m: Optional[Metrics]) -> str:
    if m is None:
        return "No trades to report."
    pf = "inf" if m.profit_factor == math.inf else f"{m.profit_factor:.3f}"
    return (
        "Trades            : {trades}\n"
        "Win rate          : {win_rate_pct:.2f}% ({wins}W / {losses}L)\n"
        "Gross PnL         : ₹{gross_pnl:.2f}\n"
        "Charges           : ₹{charges:.2f}\n"
        "Net PnL           : ₹{net_pnl:.2f}\n"
        "Avg win / loss    : ₹{avg_win:.2f} / ₹{avg_loss:.2f}\n"
        "Profit factor     : {pf}\n"
        "Expectancy / trade: ₹{expectancy:.2f}\n"
        "Max drawdown      : ₹{max_drawdown:.2f} ({max_drawdown_pct:.2f}%)\n"
        "Sharpe (daily)    : {sharpe_daily:.3f}\n"
        "Sharpe (annual)   : {sharpe_annual:.3f}\n"
        "Best / worst day  : ₹{best_day:.2f} / ₹{worst_day:.2f}\n"
    ).format(pf=pf, **m.as_dict())
