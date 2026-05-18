import pytest

from backtest.costs import CostModel


class TestCostModel:
    def test_winning_trade_has_positive_charges(self):
        m = CostModel()
        charges = m.round_trip_charges(entry_premium=100.0, exit_premium=120.0, qty=50)
        assert charges > 0

    def test_charges_scale_with_quantity(self):
        m = CostModel()
        c1 = m.round_trip_charges(100.0, 120.0, qty=50)
        c2 = m.round_trip_charges(100.0, 120.0, qty=100)
        # Brokerage is flat per order but everything else scales linearly →
        # doubling qty must produce strictly more charges but less than double.
        assert c1 < c2 < 2 * c1

    def test_brokerage_floor(self):
        # Even a microscopic trade pays the flat brokerage for two legs.
        m = CostModel()
        charges = m.round_trip_charges(0.01, 0.01, qty=1)
        assert charges >= m.brokerage_per_order * 2

    def test_slippage_buy_adds_ticks(self):
        m = CostModel(slippage_ticks=2.0, tick_size=0.05)
        assert m.apply_slippage_buy(100.0) == pytest.approx(100.10)

    def test_slippage_sell_subtracts_ticks(self):
        m = CostModel(slippage_ticks=2.0, tick_size=0.05)
        assert m.apply_slippage_sell(100.0) == pytest.approx(99.90)

    def test_slippage_sell_never_negative(self):
        m = CostModel(slippage_ticks=1000.0, tick_size=0.05)
        assert m.apply_slippage_sell(0.01) == 0.0

    def test_zero_cost_override(self):
        m = CostModel(
            brokerage_per_order=0,
            stt_pct_on_sell_premium=0,
            exchange_charge_pct=0,
            sebi_pct=0,
            stamp_duty_pct_on_buy=0,
            gst_pct=0,
        )
        assert m.round_trip_charges(100.0, 110.0, 50) == 0.0
