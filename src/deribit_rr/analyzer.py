"""Risk Reversal analysis.

Computes RR = IV_call_25d - IV_put_25d for a given expiry.
Delta is computed via Black-Scholes formula.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from math import erf, exp, log, pi, sqrt
from statistics import mean
from typing import Any

import numpy as np

from deribit_rr.client import OptionQuote


def _norm_cdf(x: float) -> float:
    """Standard normal CDF using error function — no scipy needed."""
    return 0.5 * (1.0 + erf(x / sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    """Standard normal probability density function."""
    return exp(-0.5 * x * x) / sqrt(2.0 * pi)

SECONDS_PER_YEAR = 365.25 * 24 * 60 * 60


def _time_to_expiry(expiry: datetime) -> float:
    """Years from now until expiry."""
    now = datetime.now(timezone.utc)
    return max((expiry - now).total_seconds() / SECONDS_PER_YEAR, 1e-10)


def _black_scholes_delta(
    kind: str, S: float, K: float, T: float, sigma: float, r: float = 0.0,
) -> float:
    """Black-Scholes delta for a European option."""
    if sigma <= 0 or T <= 0:
        return 0.0
    d1 = (log(S / K) + (r + 0.5 * sigma * sigma) * T) / (sigma * sqrt(T))
    if kind == "call":
        return float(_norm_cdf(d1))
    else:
        return float(_norm_cdf(d1) - 1.0)


def _black_scholes_price(
    kind: str, S: float, K: float, T: float, sigma: float, r: float = 0.0,
) -> float:
    """Black-Scholes theoretical price for a European option."""
    if sigma <= 0 or T <= 0:
        return max(0.0, (S - K) if kind == "call" else (K - S))
    d1 = (log(S / K) + (r + 0.5 * sigma * sigma) * T) / (sigma * sqrt(T))
    d2 = d1 - sigma * sqrt(T)
    if kind == "call":
        return float(S * _norm_cdf(d1) - K * exp(-r * T) * _norm_cdf(d2))
    else:
        return float(K * exp(-r * T) * _norm_cdf(-d2) - S * _norm_cdf(-d1))


def _vega(
    S: float, K: float, T: float, sigma: float, r: float = 0.0,
) -> float:
    """Black-Scholes vega — sensitivity of price to IV.

    Returns vega as the dollar change per 1.0 (100%) change in volatility.
    To get per-1-percentage-point change, multiply by 0.01.
    """
    if sigma <= 0 or T <= 0:
        return 0.0
    d1 = (log(S / K) + (r + 0.5 * sigma * sigma) * T) / (sigma * sqrt(T))
    return float(S * _norm_pdf(d1) * sqrt(T))


_MAX_IV = 5.0          # 500% — sanity cap
_MAX_ITER = 100
_TOLERANCE = 1e-8


def iv_solver(
    price: float, S: float, K: float, T: float, kind: str,
    r: float = 0.0, guess: float = 0.3,
) -> float | None:
    """Back out implied volatility from a market price via Newton-Raphson.

    Args:
        price: Market price of the option (in same units as S and K, e.g. USD)
        S: Underlying spot price
        K: Strike price
        T: Time to expiry in years
        kind: "call" or "put"
        r: Risk-free rate (0 for crypto)
        guess: Initial IV guess (decimal, e.g. 0.30 = 30%)

    Returns:
        IV in decimal (e.g. 0.45 = 45%), or None if solver fails
    """
    if price <= 0 or T <= 0:
        return None

    sigma = guess

    # Check if price is below intrinsic value (arbitrage)
    intrinsic = max(0.0, (S - K) if kind == "call" else (K - S))
    if price < intrinsic:
        return None

    for _ in range(_MAX_ITER):
        bs_price = _black_scholes_price(kind, S, K, T, sigma, r)
        diff = bs_price - price

        if abs(diff) < _TOLERANCE:
            return float(sigma)

        v = _vega(S, K, T, sigma, r)
        if abs(v) < 1e-12:
            # vega collapsed — won't converge
            return None

        sigma = sigma - diff / v
        sigma = max(0.005, min(_MAX_IV, sigma))  # clamp 0.5%–500%

    return None  # did not converge


@dataclass
class RiskReversalSnapshot:
    """Risk Reversal value for a given expiry."""
    expiry: datetime
    rr_value: float | None  # percentage points
    call_iv: float | None
    put_iv: float | None
    call_strike: float | None
    put_strike: float | None
    call_delta: float | None
    put_delta: float | None
    call_count: int
    put_count: int
    underlying_price: float | None
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


def compute_rr(
    quotes: list[OptionQuote],
    target_delta: float = 0.25,
    tolerance: float = 0.05,
) -> list[RiskReversalSnapshot]:
    """Compute Risk Reversal for each expiry.
    
    For each expiry, finds the call and put closest to target_delta,
    computing delta via Black-Scholes.
    RR = IV_call - IV_put.

    Args:
        quotes: List of option quotes from get_option_quotes()
        target_delta: Target delta (0.25 = 25-delta RR)
        tolerance: How far from target delta to still consider

    Returns:
        List of RiskReversalSnapshot per expiry
    """
    # Group by expiry
    by_expiry: dict[int, list[OptionQuote]] = {}
    for q in quotes:
        if q.mark_iv is None or q.underlying_price is None:
            continue
        exp_ts = int(q.expiry.timestamp())
        if exp_ts not in by_expiry:
            by_expiry[exp_ts] = []
        by_expiry[exp_ts].append(q)

    results: list[RiskReversalSnapshot] = []

    for exp_ts, exp_quotes in sorted(by_expiry.items()):
        expiry = exp_quotes[0].expiry
        T = _time_to_expiry(expiry)

        # Get underlying price from first quote
        underlying = float(exp_quotes[0].underlying_price)

        # Separate calls and puts, compute delta for each
        calls: list[dict[str, Any]] = []
        puts: list[dict[str, Any]] = []

        for q in exp_quotes:
            if q.mark_iv is None or q.underlying_price is None:
                continue
            S = float(q.underlying_price)
            K = float(q.strike)
            sigma = q.mark_iv / 100.0  # convert % to decimal
            delta = _black_scholes_delta(q.kind, S, K, T, sigma)

            entry = {
                "strike": K,
                "iv": q.mark_iv,
                "delta": delta,
            }
            if q.kind == "call":
                calls.append(entry)
            else:
                puts.append(entry)

        if not calls or not puts:
            continue

        # Find closest to target delta
        target_call = target_delta
        target_put = -target_delta

        calls.sort(key=lambda x: abs(x["delta"] - target_call))
        puts.sort(key=lambda x: abs(x["delta"] - target_put))

        best_call = calls[0]
        best_put = puts[0]

        call_iv = best_call["iv"] if abs(best_call["delta"] - target_call) <= tolerance else None
        put_iv = best_put["iv"] if abs(best_put["delta"] - target_put) <= tolerance else None

        rr = (call_iv - put_iv) if (call_iv is not None and put_iv is not None) else None

        results.append(RiskReversalSnapshot(
            expiry=expiry,
            rr_value=rr,
            call_iv=call_iv,
            put_iv=put_iv,
            call_strike=float(best_call["strike"]),
            put_strike=float(best_put["strike"]),
            call_delta=float(best_call["delta"]),
            put_delta=float(best_put["delta"]),
            call_count=len(calls),
            put_count=len(puts),
            underlying_price=underlying,
        ))

    return results
