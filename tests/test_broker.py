import os
import tempfile

import pytest

from algorithm.broker import (
    DhanBroker, Order, OrderManager, OrderRequest, OrderSide, OrderStatus, OrderType,
    _apply_response,
)
from algorithm.ledger import TradeLedger


def make_req() -> OrderRequest:
    return OrderRequest(
        security_id="999999",
        exchange_segment="NSE_FNO",
        symbol="NIFTY24500CE",
        side=OrderSide.BUY,
        qty=50,
        order_type=OrderType.MARKET,
    )


def make_order(status: OrderStatus = OrderStatus.PENDING) -> Order:
    return Order(client_order_id="cid-test", request=make_req(), status=status)


class TestApplyResponse:
    def test_rejected_response_sets_status(self):
        order = make_order()
        result = _apply_response(order, {"status": "failure", "data": {"errorMessage": "boom"}})
        assert result.status == OrderStatus.REJECTED
        assert result.reject_reason == "boom"

    def test_filled_response(self):
        order = make_order()
        result = _apply_response(order, {
            "status": "success",
            "data": {"orderId": "BID-1", "orderStatus": "TRADED",
                     "filledQty": 50, "averagePrice": 100.5},
        })
        assert result.status == OrderStatus.FILLED
        assert result.broker_order_id == "BID-1"
        assert result.filled_qty == 50
        assert result.avg_fill_price == 100.5

    def test_pending_response(self):
        order = make_order()
        result = _apply_response(order, {"status": "success", "data": {"orderId": "BID-2"}})
        assert result.status == OrderStatus.PLACED
        assert result.broker_order_id == "BID-2"

    def test_malformed_response_is_rejected(self):
        order = make_order()
        result = _apply_response(order, "not a dict")
        assert result.status == OrderStatus.REJECTED


class _FakeSDK:
    """A canned dhanhq() stand-in for testing the DhanBroker wrapper."""

    def __init__(self):
        self.calls: list = []

    def place_order(self, **kw):
        self.calls.append(("place_order", kw))
        return {"status": "success", "data": {"orderId": "BID-7", "orderStatus": "TRANSIT"}}

    def cancel_order(self, **kw):
        self.calls.append(("cancel_order", kw))
        return {"status": "success"}

    def modify_order(self, **kw):
        self.calls.append(("modify_order", kw))
        return {"status": "success", "data": {"orderId": "BID-7", "orderStatus": "PENDING"}}


class _FakeDhanClient:
    class _Rest:
        def __init__(self, sdk):
            self.client = sdk
    def __init__(self, sdk):
        self.rest = self._Rest(sdk)


@pytest.fixture
def ledger():
    with tempfile.TemporaryDirectory() as tmp:
        yield TradeLedger(os.path.join(tmp, "ledger.sqlite3"))


class TestOrderManager:
    def test_place_persists_and_returns_order(self, ledger):
        sdk = _FakeSDK()
        broker = DhanBroker(_FakeDhanClient(sdk))
        mgr = OrderManager(broker, ledger)

        order = mgr.place(make_req())
        assert order.broker_order_id == "BID-7"
        assert order.status == OrderStatus.PLACED
        assert sdk.calls[0][0] == "place_order"

        # Confirm row in ledger.
        import sqlite3
        conn = sqlite3.connect(ledger.db_path)
        try:
            row = conn.execute(
                "SELECT broker_order_id, status FROM orders WHERE client_order_id = ?",
                (order.client_order_id,),
            ).fetchone()
        finally:
            conn.close()
        assert row == ("BID-7", "PLACED")

    def test_cancel_terminal_state(self, ledger):
        sdk = _FakeSDK()
        broker = DhanBroker(_FakeDhanClient(sdk))
        mgr = OrderManager(broker, ledger)
        order = mgr.place(make_req())
        cancelled = mgr.cancel(order)
        assert cancelled.status == OrderStatus.CANCELLED

    def test_open_orders_excludes_terminal(self, ledger):
        sdk = _FakeSDK()
        broker = DhanBroker(_FakeDhanClient(sdk))
        mgr = OrderManager(broker, ledger)
        o1 = mgr.place(make_req())
        o2 = mgr.place(make_req())
        mgr.cancel(o1)
        open_orders = mgr.open_orders()
        assert len(open_orders) == 1
        assert open_orders[0].client_order_id == o2.client_order_id
