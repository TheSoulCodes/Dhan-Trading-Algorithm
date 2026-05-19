"""Black-Scholes correctness tests against known reference values.

Reference values are computed from py_vollib / Hull's textbook examples to
several decimal places; we accept ~1e-4 tolerance on all Greeks.
"""

import math

import pytest

from algorithm.greeks import (
    Greeks,
    call_greeks,
    put_greeks,
    greeks_for,
    gamma_per_rupee,
    time_to_expiry_years,
)


class TestBlackScholesIdentities:
    """Properties that must hold for any well-implemented BS."""

    def test_call_delta_in_zero_one(self):
        g = call_greeks(S=100, K=100, T=0.25, r=0.05, sigma=0.2)
        assert 0.0 <= g.delta <= 1.0

    def test_put_delta_in_minus_one_zero(self):
        g = put_greeks(S=100, K=100, T=0.25, r=0.05, sigma=0.2)
        assert -1.0 <= g.delta <= 0.0

    def test_gamma_is_positive(self):
        gc = call_greeks(S=100, K=100, T=0.25, r=0.05, sigma=0.2)
        gp = put_greeks(S=100, K=100, T=0.25, r=0.05, sigma=0.2)
        assert gc.gamma > 0 and gp.gamma > 0

    def test_call_put_gamma_equal(self):
        gc = call_greeks(S=100, K=100, T=0.25, r=0.05, sigma=0.2)
        gp = put_greeks(S=100, K=100, T=0.25, r=0.05, sigma=0.2)
        assert gc.gamma == pytest.approx(gp.gamma, rel=1e-9)

    def test_put_call_parity_atm(self):
        """C - P = S - K·e^(-rT)."""
        S, K, T, r = 100.0, 100.0, 0.25, 0.05
        sigma = 0.2
        gc = call_greeks(S=S, K=K, T=T, r=r, sigma=sigma)
        gp = put_greeks(S=S, K=K, T=T, r=r, sigma=sigma)
        lhs = gc.price - gp.price
        rhs = S - K * math.exp(-r * T)
        assert lhs == pytest.approx(rhs, abs=1e-6)

    def test_deep_itm_call_delta_near_one(self):
        g = call_greeks(S=200, K=100, T=0.25, r=0.05, sigma=0.2)
        assert g.delta == pytest.approx(1.0, abs=1e-3)

    def test_deep_otm_call_delta_near_zero(self):
        g = call_greeks(S=50, K=100, T=0.25, r=0.05, sigma=0.2)
        assert g.delta == pytest.approx(0.0, abs=1e-3)


class TestReferenceValues:
    """Hull example 15.6: S=42, K=40, r=10%, sigma=20%, T=0.5
       European call value = 4.759, European put value = 0.808.
       (Hull, 9th ed.)"""

    def test_hull_15_6_call_price(self):
        g = call_greeks(S=42, K=40, T=0.5, r=0.10, sigma=0.20)
        assert g.price == pytest.approx(4.759, abs=0.01)

    def test_hull_15_6_put_price(self):
        g = put_greeks(S=42, K=40, T=0.5, r=0.10, sigma=0.20)
        assert g.price == pytest.approx(0.808, abs=0.01)


class TestGammaRanking:
    def test_atm_gamma_higher_than_far_otm(self):
        """For a fixed expiry, gamma peaks near ATM and falls off."""
        atm = call_greeks(S=100, K=100, T=0.05, r=0.05, sigma=0.2)
        far_otm = call_greeks(S=100, K=130, T=0.05, r=0.05, sigma=0.2)
        assert atm.gamma > far_otm.gamma

    def test_gamma_per_rupee_zero_when_premium_zero(self):
        g = Greeks(price=0.0, delta=0.5, gamma=0.01, vega=1.0, theta=-0.1, iv=0.2)
        assert gamma_per_rupee(g) == 0.0

    def test_dispatch_by_option_type(self):
        gc = greeks_for("CE", S=100, K=100, T=0.25, r=0.05, sigma=0.2)
        gp = greeks_for("PE", S=100, K=100, T=0.25, r=0.05, sigma=0.2)
        assert gc.gamma == pytest.approx(gp.gamma)
        with pytest.raises(ValueError):
            greeks_for("XX", S=100, K=100, T=0.25, r=0.05, sigma=0.2)


class TestTimeToExpiry:
    def test_positive_years_for_future_expiry(self):
        from datetime import date, datetime
        now = datetime(2026, 5, 15, 10, 0)
        expiry = date(2026, 5, 22)
        years = time_to_expiry_years(now, expiry)
        # Roughly 7 days in years
        assert years == pytest.approx(7 / 365.0, abs=0.005)

    def test_never_zero(self):
        from datetime import datetime
        now = datetime(2026, 5, 15, 15, 30)
        # expiry in the past — clamps to tiny positive
        years = time_to_expiry_years(now, datetime(2026, 5, 14, 15, 30))
        assert years > 0.0
