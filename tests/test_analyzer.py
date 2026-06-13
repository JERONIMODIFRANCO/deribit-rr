"""Tests for the Risk Reversal analyzer."""

from datetime import datetime, timezone
from decimal import Decimal
from math import isclose

from deribit_rr.analyzer import (
    _black_scholes_price,
    _vega,
    compute_rr,
    iv_solver,
)
from deribit_rr.client import OptionQuote


def _make_quote(
    kind: str, strike: int, mark_iv: float, delta: float,
    expiry: datetime,
) -> OptionQuote:
    return OptionQuote(
        instrument_name=f"BTC-{expiry.strftime('%d%b%y').upper()}-{strike}-{'C' if kind == 'call' else 'P'}",
        kind=kind,
        strike=Decimal(str(strike)),
        expiry=expiry,
        mark_iv=mark_iv,
        bid_iv=mark_iv,
        ask_iv=mark_iv,
        delta=delta,
        underlying_price=Decimal("100000"),
    )


def test_compute_rr_bullish():
    """Bullish market: calls more expensive than puts."""
    expiry = datetime(2027, 12, 25, tzinfo=timezone.utc)

    quotes = [
        # K=185K, IV=55% → delta ≈ 0.287 (within 0.05 of 0.25)
        _make_quote("call", 185000, 55.0, 0.25, expiry),
        # K=80K, IV=45% → delta ≈ -0.249 (within 0.05 of -0.25)
        _make_quote("put", 80000, 45.0, -0.25, expiry),
    ]

    results = compute_rr(quotes)
    assert len(results) == 1
    assert results[0].rr_value is not None
    assert results[0].rr_value > 0  # bullish


def test_compute_rr_bearish():
    """Bearish market: puts more expensive than calls."""
    expiry = datetime(2027, 12, 25, tzinfo=timezone.utc)

    quotes = [
        # K=185K, IV=45% → delta ≈ 0.205 (within 0.05 of 0.25)
        _make_quote("call", 185000, 45.0, 0.25, expiry),
        # K=80K, IV=55% → delta ≈ -0.252 (within 0.05 of -0.25)
        _make_quote("put", 80000, 55.0, -0.25, expiry),
    ]

    results = compute_rr(quotes)
    assert len(results) == 1
    assert results[0].rr_value is not None
    assert results[0].rr_value < 0  # bearish


def test_compute_rr_multiple_expiries():
    """Multiple expiries produce separate snapshots."""
    expiry1 = datetime(2026, 12, 25, tzinfo=timezone.utc)
    expiry2 = datetime(2027, 12, 25, tzinfo=timezone.utc)

    quotes = [
        # expiry1: T≈0.534y — K=140K IV=52% (δ≈0.231), K=85K IV=44% (δ≈-0.252)
        _make_quote("call", 140000, 52.0, 0.25, expiry1),
        _make_quote("put", 85000, 44.0, -0.25, expiry1),
        # expiry2: T≈1.533y — K=185K IV=52% (δ≈0.263), K=80K IV=44% (δ≈-0.248)
        _make_quote("call", 185000, 52.0, 0.25, expiry2),
        _make_quote("put", 80000, 44.0, -0.25, expiry2),
    ]

    results = compute_rr(quotes)
    assert len(results) == 2
    assert results[0].expiry == expiry1
    assert results[1].expiry == expiry2


def test_compute_rr_no_delta_match():
    """No options near target delta returns None for RR."""
    expiry = datetime(2026, 12, 25, tzinfo=timezone.utc)

    quotes = [
        # ATM call — delta ≈ 0.57 (way outside tolerance=0.03)
        _make_quote("call", 100000, 50.0, 0.50, expiry),
        # ATM put — delta ≈ -0.43 (way outside tolerance=0.03)
        _make_quote("put", 100000, 45.0, -0.50, expiry),
    ]

    results = compute_rr(quotes, tolerance=0.03)
    assert len(results) == 1
    assert results[0].rr_value is None  # couldn't compute


# ── Black-Scholes price ─────────────────────────────────────────────────────


def test_bs_price_atm_call():
    """ATM call with 0 vol → intrinsic only (S=K so 0)."""
    p = _black_scholes_price("call", S=100, K=100, T=1.0, sigma=0.0)
    assert p == 0.0


def test_bs_price_itm_call():
    """ITM call with 0 vol → intrinsic."""
    p = _black_scholes_price("call", S=110, K=100, T=1.0, sigma=0.0)
    assert p == 10.0


def test_bs_price_atm_with_vol():
    """ATM call with 20% vol gives positive time value."""
    p = _black_scholes_price("call", S=100, K=100, T=1.0, sigma=0.20, r=0.0)
    assert 5.0 < p < 12.0  # rough sanity check


def test_bs_price_put_call_parity():
    """Put-Call parity: C - P = S - K*e^(-rT)."""
    S, K, T, sigma, r = 100.0, 105.0, 0.5, 0.25, 0.0
    call = _black_scholes_price("call", S, K, T, sigma, r)
    put = _black_scholes_price("put", S, K, T, sigma, r)
    assert isclose(call - put, S - K, abs_tol=0.01)


# ── Vega ────────────────────────────────────────────────────────────────────


def test_vega_positive():
    """Vega is always positive (more vol → more expensive)."""
    v = _vega(S=100, K=100, T=1.0, sigma=0.20)
    assert v > 0


def test_vega_zero_for_no_vol():
    """Zero vol or zero time → zero vega."""
    assert _vega(S=100, K=100, T=0, sigma=0.20) == 0.0
    assert _vega(S=100, K=100, T=1.0, sigma=0.0) == 0.0


# ── IV Solver ────────────────────────────────────────────────────────────────


def test_iv_solver_known_price():
    """Feed a known BS price back in → recover the original IV."""
    S, K, T, sigma, r = 100.0, 105.0, 0.5, 0.35, 0.0
    price = _black_scholes_price("call", S, K, T, sigma, r)
    recovered = iv_solver(price, S, K, T, "call", r)
    assert recovered is not None
    assert isclose(recovered, sigma, rel_tol=1e-4)


def test_iv_solver_deep_itm():
    """Deep ITM: price ≈ intrinsic regardless of vol, solver returns guess."""
    S, K, T = 200.0, 100.0, 0.01,  # 0.01 years = ~3.65 days
    price = _black_scholes_price("call", S, K, T, 0.5)
    # vega ≈ 0 for deep ITM + short expiry → solver can't converge
    recovered = iv_solver(price, S, K, T, "call")
    # May return None (vega collapse) or the initial guess (diff within tol)
    assert recovered is None or recovered == 0.3


def test_iv_solver_zero_price():
    """Zero price → None."""
    assert iv_solver(0.0, S=100, K=100, T=1.0, kind="call") is None
