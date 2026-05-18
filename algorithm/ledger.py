"""Durable trade + order ledger backed by SQLite.

Replaces the single CSV log with a queryable store that supports daily
P&L reconciliation against broker statements and survives crashes mid-run.

Tables:
    trades     — one row per closed trade (paper or live)
    orders     — one row per order lifecycle event (live only)
    positions  — current open positions snapshot
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator, Optional

from algorithm.state import TradeContext

logger = logging.getLogger("algorithm.ledger")

_DDL = [
    """
    CREATE TABLE IF NOT EXISTS trades (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        entry_time TEXT NOT NULL,
        exit_time TEXT NOT NULL,
        strike TEXT NOT NULL,
        option_security_id TEXT NOT NULL,
        option_type TEXT NOT NULL,
        timeframe_used TEXT,
        entry_premium REAL NOT NULL,
        exit_premium REAL NOT NULL,
        qty INTEGER NOT NULL,
        gross_pnl REAL NOT NULL,
        charges REAL NOT NULL,
        net_pnl REAL NOT NULL,
        sl_level INTEGER,
        exit_reason TEXT,
        vix_at_entry REAL,
        ema_used INTEGER,
        atm_premium_at_entry REAL,
        mode TEXT NOT NULL DEFAULT 'paper',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        client_order_id TEXT NOT NULL UNIQUE,
        broker_order_id TEXT,
        security_id TEXT NOT NULL,
        exchange_segment TEXT,
        symbol TEXT,
        side TEXT NOT NULL,
        order_type TEXT NOT NULL,
        qty INTEGER NOT NULL,
        price REAL,
        status TEXT NOT NULL,
        filled_qty INTEGER NOT NULL DEFAULT 0,
        avg_fill_price REAL,
        reject_reason TEXT,
        placed_at TEXT,
        last_updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS positions (
        security_id TEXT PRIMARY KEY,
        symbol TEXT,
        side TEXT NOT NULL,
        qty INTEGER NOT NULL,
        avg_price REAL NOT NULL,
        opened_at TEXT NOT NULL,
        last_updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_trades_exit_time ON trades(exit_time)",
    "CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status)",
]


class TradeLedger:
    def __init__(self, db_path: str = "ledger.sqlite3", mode: str = "paper"):
        self.db_path = db_path
        self.mode = mode
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with self._conn() as conn:
            for stmt in _DDL:
                conn.execute(stmt)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(self.db_path)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            try:
                yield conn
                conn.commit()
            finally:
                conn.close()

    # ------------------------------------------------------------------ trades

    def record_trade(
        self,
        context: TradeContext,
        exit_time: str,
        exit_premium: float,
        exit_reason: str,
        qty: int,
        gross_pnl: float,
        charges: float,
        net_pnl: float,
    ) -> int:
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO trades (
                    entry_time, exit_time, strike, option_security_id, option_type,
                    timeframe_used, entry_premium, exit_premium, qty,
                    gross_pnl, charges, net_pnl,
                    sl_level, exit_reason, vix_at_entry, ema_used,
                    atm_premium_at_entry, mode, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    context.entry_time, exit_time, context.strike,
                    context.option_security_id, context.option_type,
                    context.timeframe_used, context.entry_premium, exit_premium, qty,
                    gross_pnl, charges, net_pnl,
                    context.sl_level, exit_reason, context.vix_at_entry, context.ema_used,
                    context.atm_premium_at_entry, self.mode,
                    datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds"),
                ),
            )
            return cur.lastrowid

    def daily_pnl(self) -> "list[tuple[str, float]]":
        with self._conn() as conn:
            return list(
                conn.execute(
                    "SELECT substr(exit_time, 1, 10) AS day, SUM(net_pnl) "
                    "FROM trades WHERE mode = ? GROUP BY day ORDER BY day",
                    (self.mode,),
                )
            )

    # ------------------------------------------------------------------ orders

    def upsert_order(
        self,
        client_order_id: str,
        broker_order_id: Optional[str],
        security_id: str,
        exchange_segment: Optional[str],
        symbol: Optional[str],
        side: str,
        order_type: str,
        qty: int,
        price: Optional[float],
        status: str,
        filled_qty: int = 0,
        avg_fill_price: Optional[float] = None,
        reject_reason: Optional[str] = None,
    ) -> None:
        now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO orders (
                    client_order_id, broker_order_id, security_id, exchange_segment,
                    symbol, side, order_type, qty, price, status, filled_qty,
                    avg_fill_price, reject_reason, placed_at, last_updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(client_order_id) DO UPDATE SET
                    broker_order_id = COALESCE(excluded.broker_order_id, broker_order_id),
                    status = excluded.status,
                    filled_qty = excluded.filled_qty,
                    avg_fill_price = excluded.avg_fill_price,
                    reject_reason = excluded.reject_reason,
                    last_updated_at = excluded.last_updated_at
                """,
                (
                    client_order_id, broker_order_id, security_id, exchange_segment,
                    symbol, side, order_type, qty, price, status, filled_qty,
                    avg_fill_price, reject_reason, now, now,
                ),
            )

    # ------------------------------------------------------------------ positions

    def open_position(
        self,
        security_id: str,
        symbol: Optional[str],
        side: str,
        qty: int,
        avg_price: float,
    ) -> None:
        now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO positions (security_id, symbol, side, qty, avg_price, opened_at, last_updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(security_id) DO UPDATE SET
                    symbol = excluded.symbol,
                    side = excluded.side,
                    qty = excluded.qty,
                    avg_price = excluded.avg_price,
                    last_updated_at = excluded.last_updated_at
                """,
                (security_id, symbol, side, qty, avg_price, now, now),
            )

    def close_position(self, security_id: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM positions WHERE security_id = ?", (security_id,))

    def open_positions(self) -> "list[dict]":
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT security_id, symbol, side, qty, avg_price, opened_at FROM positions"
            ).fetchall()
            return [
                {"security_id": r[0], "symbol": r[1], "side": r[2], "qty": r[3],
                 "avg_price": r[4], "opened_at": r[5]}
                for r in rows
            ]
