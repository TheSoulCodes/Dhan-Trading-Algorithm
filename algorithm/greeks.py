"""Black-Scholes Greeks for European-style index options.

Indian index options (NIFTY, BANKNIFTY, SENSEX) are cash-settled European
weeklies/monthlies, so plain BS is the right model — no early-exercise
premium needed.

Inputs:
  S       — spot price of the underlying
  K       — strike price
  T       — time to expiry in YEARS (e.g. 7 days = 7/365)
  r       — risk-free rate, decimal (e.g. 0.07 for 7%)
  sigma   — implied volatility, decimal (e.g. 0.15 for 15%)
  q       — dividend yield, decimal (default 0 — indices)

Outputs (per-rupee-of-spot for delta/gamma/vega, per-day for theta):
  delta   — dPrice/dS               (call ∈ [0, 1], put ∈ [-1, 0])
  gamma   — d²Price/dS²             (same for call and put)
  vega    — dPrice/dσ (per 1.0 sigma point — divide by 100 for per-%)
  theta   — dPrice/dt PER DAY (negative for long options)

We deliberately roll our own normal CDF instead of pulling scipy — keeps
the dependency surface small.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Greeks:
    price: float       # theoretical premium per unit
    delta: float
    gamma: float
    vega: float        # per 1.0 σ (i.e. dPrice / d(sigma))
    theta: float       # per day
    iv: float          # echoed input — handy when callers pass empirical IV


def _norm_cdf(x: float) -> float:
    """Standard normal cumulative distribution, via the error function."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _bs_d1_d2(S: float, K: float, T: float, r: float, sigma: float, q: float):
    if S <= 0 or K <= 0 or T <= 0 or sigma <= 0:
        raise ValueError(
            f"Invalid BS input: S={S}, K={K}, T={T}, sigma={sigma}"
        )
    sqrt_t = math.sqrt(T)
    d1 = (math.log(S / K) + (r - q + 0.5 * sigma * sigma) * T) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    return d1, d2


def call_greeks(
    S: float, K: float, T: float, r: float, sigma: float, q: float = 0.0
) -> Greeks:
    d1, d2 = _bs_d1_d2(S, K, T, r, sigma, q)
    discount_r = math.exp(-r * T)
    discount_q = math.exp(-q * T)
    Nd1 = _norm_cdf(d1)
    Nd2 = _norm_cdf(d2)
    n_d1 = _norm_pdf(d1)

    price = S * discount_q * Nd1 - K * discount_r * Nd2
    delta = discount_q * Nd1
    gamma = discount_q * n_d1 / (S * sigma * math.sqrt(T))
    vega = S * discount_q * n_d1 * math.sqrt(T)
    theta_year = (
        -(S * discount_q * n_d1 * sigma) / (2 * math.sqrt(T))
        - r * K * discount_r * Nd2
        + q * S * discount_q * Nd1
    )
    return Greeks(price=price, delta=delta, gamma=gamma,
                  vega=vega, theta=theta_year / 365.0, iv=sigma)


def put_greeks(
    S: float, K: float, T: float, r: float, sigma: float, q: float = 0.0
) -> Greeks:
    d1, d2 = _bs_d1_d2(S, K, T, r, sigma, q)
    discount_r = math.exp(-r * T)
    discount_q = math.exp(-q * T)
    N_minus_d1 = _norm_cdf(-d1)
    N_minus_d2 = _norm_cdf(-d2)
    n_d1 = _norm_pdf(d1)

    price = K * discount_r * N_minus_d2 - S * discount_q * N_minus_d1
    delta = -discount_q * N_minus_d1
    gamma = discount_q * n_d1 / (S * sigma * math.sqrt(T))
    vega = S * discount_q * n_d1 * math.sqrt(T)
    theta_year = (
        -(S * discount_q * n_d1 * sigma) / (2 * math.sqrt(T))
        + r * K * discount_r * N_minus_d2
        - q * S * discount_q * N_minus_d1
    )
    return Greeks(price=price, delta=delta, gamma=gamma,
                  vega=vega, theta=theta_year / 365.0, iv=sigma)


def greeks_for(option_type: str, **kwargs) -> Greeks:
    if option_type.upper() == "CE":
        return call_greeks(**kwargs)
    if option_type.upper() == "PE":
        return put_greeks(**kwargs)
    raise ValueError(f"Unknown option_type {option_type!r}, expected CE or PE")


def time_to_expiry_years(now, expiry_date) -> float:
    """Years between a datetime ``now`` and a ``date``/``datetime`` ``expiry_date``.

    Indian index weeklies expire at 15:30 IST on expiry day. We approximate
    that by setting expiry to that exact moment.
    """
    from datetime import datetime, time as dtime
    expiry = (
        expiry_date
        if isinstance(expiry_date, datetime)
        else datetime.combine(expiry_date, dtime(15, 30))
    )
    seconds = (expiry - now).total_seconds()
    return max(seconds / (365.0 * 24 * 3600), 1e-6)  # never zero — avoid div-by-zero in BS


def gamma_per_rupee(g: Greeks) -> float:
    """A common ranking metric for "which OTM is the best gamma play":
    how much gamma exposure do I get per ₹1 of premium paid? Higher = better."""
    if g.price <= 0:
        return 0.0
    return g.gamma / g.price
