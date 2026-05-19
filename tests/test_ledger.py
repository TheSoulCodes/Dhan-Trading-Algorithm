import os
import tempfile

import pytest

from algorithm.broker import OrderStatus
from algorithm.ledger import TradeLedger
from algorithm.state import TradeContext


def make_context() -> TradeContext:
    return TradeContext(
        entry_time="2026-05-15 10:00:00",
        strike="NIFTY26MAY24500CE",
        option_security_id="999999",
        option_exchange_segment="NSE_FNO",
        option_type="CE",
        timeframe_used="5m",
        timeframe_min=5,
        entry_premium=100.0,
        atm_premium_at_entry=120.0,
        vix_at_entry=15.0,
        ema_used=18,
        lots=1,
        atm_side_security_id="888888",
        current_sl=87.5,
    )


@pytest.fixture
def ledger():
    with tempfile.TemporaryDirectory() as tmp:
        yield TradeLedger(os.path.join(tmp, "ledger.sqlite3"), mode="backtest")


class TestTradeLedger:
    def test_record_and_aggregate_trade(self, ledger):
        ctx = make_context()
        ledger.record_trade(
            context=ctx, exit_time="2026-05-15 10:30:00", exit_premium=120.0,
            exit_reason="target_30", qty=50, gross_pnl=1000.0, charges=90.0, net_pnl=910.0,
        )
        daily = ledger.daily_pnl()
        assert daily == [("2026-05-15", 910.0)]

    def test_orders_upsert(self, ledger):
        ledger.upsert_order(
            client_order_id="cid-1", broker_order_id=None,
            security_id="999999", exchange_segment="NSE_FNO", symbol="NIFTY",
            side="BUY", order_type="MARKET", qty=50, price=None,
            status=OrderStatus.PENDING.value,
        )
        ledger.upsert_order(
            client_order_id="cid-1", broker_order_id="BID-42",
            security_id="999999", exchange_segment="NSE_FNO", symbol="NIFTY",
            side="BUY", order_type="MARKET", qty=50, price=None,
            status=OrderStatus.FILLED.value, filled_qty=50, avg_fill_price=100.5,
        )
        # The second upsert should have updated, not duplicated.
        import sqlite3
        conn = sqlite3.connect(ledger.db_path)
        try:
            rows = conn.execute(
                "SELECT broker_order_id, status, filled_qty, avg_fill_price FROM orders WHERE client_order_id = ?",
                ("cid-1",),
            ).fetchall()
        finally:
            conn.close()
        assert rows == [("BID-42", "FILLED", 50, 100.5)]

    def test_positions_open_and_close(self, ledger):
        ledger.open_position("999999", "NIFTY24500CE", "BUY", 50, 100.0)
        assert len(ledger.open_positions()) == 1
        ledger.close_position("999999")
        assert ledger.open_positions() == []
