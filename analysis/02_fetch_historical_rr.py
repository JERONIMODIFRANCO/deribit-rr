"""
02_fetch_historical_rr.py

Historical validation: compute Risk Reversal for **one** past date (April 1, 2026)
on one expiry (24APR26) and compare with actual BTC price movement.

Flow:
  1. Fetch OHLC for selected strikes via TradingView chart data
  2. Get closing prices for April 1, 2026
  3. Convert BTC-denominated prices to USD using spot
  4. Back out IV via Newton-Raphson (Black-Scholes)
  5. Compute delta for each strike → find 25-delta call & put
  6. RR = IV_call_25d - IV_put_25d
  7. Compare with actual BTC movement: Apr 1 → Apr 24

Usage:
    python analysis/02_fetch_historical_rr.py
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

from deribit_rr.analyzer import (
    _black_scholes_delta,
    _black_scholes_price,
    iv_solver,
)
from deribit_rr.client import DeribitClient

# ── Config ──────────────────────────────────────────────────────────────────

TARGET_DATE = datetime(2026, 4, 1, tzinfo=timezone.utc)
EXPIRY = datetime(2026, 4, 24, 8, 0, tzinfo=timezone.utc)  # Deribit weekly expiry
SPOT_USD = 66_910.0  # BTC spot on April 1, 2026 (verified)

# Strikes to sample (in USD), balanced around spot + some wings
STRIKES = [60_000, 65_000, 67_000, 70_000, 75_000, 80_000]

# Instrument name template
INSTR_TPL = "BTC-{exp}-{strike}-{side}"

PLOTS_DIR = Path(__file__).resolve().parent.parent / "analysis" / "plots"

# Black-Scholes
T_SECONDS = (EXPIRY - TARGET_DATE).total_seconds()
T_YEARS = T_SECONDS / (365.25 * 24 * 60 * 60)

print(f"\n{'=' * 72}")
print(f"  HISTORICAL RR VALIDATION")
print(f"  Date:    {TARGET_DATE.strftime('%Y-%m-%d')}")
print(f"  Expiry:  {EXPIRY.strftime('%Y-%m-%d')}")
print(f"  Tenor:   {T_YEARS:.4f} years ({T_SECONDS / 86400:.1f} days)")
print(f"  Spot:    ${SPOT_USD:,.0f}")
print(f"{'=' * 72}\n")


async def main() -> None:
    client = DeribitClient()
    try:
        # ── 1. Fetch OHLC for each strike ──────────────────────────────
        start_ms = int(TARGET_DATE.timestamp() * 1000)
        end_ms = int(time.time() * 1000)  # now — required for expired options

        instruments: list[str] = []
        for strike in STRIKES:
            exp_str = EXPIRY.strftime("%d%b%y").upper()
            instruments.append(INSTR_TPL.format(exp=exp_str, strike=strike, side="C"))
            instruments.append(INSTR_TPL.format(exp=exp_str, strike=strike, side="P"))

        print(f"  Fetching {len(instruments)} instruments from Deribit...\n")

        rows: list[dict] = []  # each row = one instrument on April 1

        for instr in instruments:
            print(f"    {instr}...", end=" ", flush=True)
            try:
                data = await client.get_tradingview_chart_data(
                    instr, start_ms, end_timestamp=end_ms, resolution="1D",
                )
            except Exception as e:
                print(f"ERR: {e}")
                continue

            result = data.get("result", {})
            if result.get("status") != "ok":
                print("no_data")
                continue

            ticks = result.get("ticks", [])
            closes = result.get("close", [])

            if not ticks or not closes:
                print("empty")
                continue

            # Find the tick closest to TARGET_DATE
            target_ts = int(TARGET_DATE.timestamp() * 1000)
            # Usually index 0 since we start at target_date
            idx = 0
            for i, t in enumerate(ticks):
                if abs(t - target_ts) < abs(ticks[idx] - target_ts):
                    idx = i

            close_btc = float(closes[idx])
            tick_dt = datetime.fromtimestamp(ticks[idx] / 1000, tz=timezone.utc)

            if close_btc <= 0:
                print(f"zero_price ({tick_dt.strftime('%m-%d')})")
                continue

            close_usd = close_btc * SPOT_USD

            # Parse strike and kind from instrument name
            parts = instr.split("-")
            strike = int(parts[2])
            kind = "call" if parts[3] == "C" else "put"

            # Back out IV
            sigma = iv_solver(close_usd, SPOT_USD, float(strike), T_YEARS, kind)
            if sigma is None:
                print(f"iv_fail (price=${close_usd:.2f})")
                continue

            # Compute delta
            delta = _black_scholes_delta(kind, SPOT_USD, float(strike), T_YEARS, sigma)

            iv_pct = sigma * 100.0
            print(f"close={close_btc:.6f} BTC (${close_usd:.2f})  IV={iv_pct:.1f}%  delta={delta:.4f}")

            rows.append({
                "instrument": instr,
                "strike": strike,
                "kind": kind,
                "close_btc": close_btc,
                "close_usd": close_usd,
                "iv": sigma,
                "iv_pct": iv_pct,
                "delta": delta,
            })

        if not rows:
            print("\n  No valid data returned. Aborting.")
            return

        # ── 2. Find 25-delta call & put ─────────────────────────────────
        calls = [r for r in rows if r["kind"] == "call"]
        puts = [r for r in rows if r["kind"] == "put"]

        if not calls or not puts:
            print("\n  Missing call or put data. Aborting.")
            return

        calls.sort(key=lambda r: abs(abs(r["delta"]) - 0.25))
        puts.sort(key=lambda r: abs(abs(r["delta"]) - 0.25))

        best_call = calls[0]
        best_put = puts[0]

        rr = best_call["iv_pct"] - best_put["iv_pct"]

        # ── 3. Print results ────────────────────────────────────────────
        print(f"\n{'=' * 72}")
        print(f"  RESULTS")
        print(f"{'=' * 72}")
        print(f"\n  {'Strike':>8} {'Type':>5} {'Price (BTC)':>12} {'Price (USD)':>12} {'IV':>8} {'Delta':>8}")
        print(f"  {'-'*8} {'-'*5} {'-'*12} {'-'*12} {'-'*8} {'-'*8}")
        for r in rows:
            print(f"  {r['strike']:>8,} {r['kind']:>5} {r['close_btc']:>12.6f} ${r['close_usd']:>10.2f} {r['iv_pct']:>7.1f}% {r['delta']:>+8.4f}")

        print(f"\n  Best 25-delta CALL: strike={best_call['strike']:,}  IV={best_call['iv_pct']:.1f}%  delta={best_call['delta']:.4f}")
        print(f"  Best 25-delta PUT:  strike={best_put['strike']:,}  IV={best_put['iv_pct']:.1f}%  delta={best_put['delta']:.4f}")
        print(f"\n  RR = {rr:+.2f}%  ({'BULLISH' if rr > 0 else 'BEARISH'})")

        # Actual BTC movement — fetch spot at expiry
        print(f"\n  Actual BTC: ${SPOT_USD:,.0f} on {TARGET_DATE.strftime('%b %d')}")
        print(f"              Expired {EXPIRY.strftime('%b %d')}...", end=" ", flush=True)
        try:
            spot_data = await client.get_tradingview_chart_data(
                "BTC-PERPETUAL", start_ms, end_timestamp=end_ms, resolution="1D",
            )
            spot_result = spot_data.get("result", {})
            spot_ticks = spot_result.get("ticks", [])
            spot_closes = spot_result.get("close", [])
            # Find tick closest to expiry date
            exp_ms = int(EXPIRY.timestamp() * 1000)
            best_idx = min(range(len(spot_ticks)), key=lambda i: abs(spot_ticks[i] - exp_ms))
            spot_at_expiry = float(spot_closes[best_idx])
            spot_move = (spot_at_expiry - SPOT_USD) / SPOT_USD * 100
            print(f"${spot_at_expiry:,.0f}  ({spot_move:+.2f}%)")

            rr_direction = "BULLISH" if rr > 0 else "BEARISH"
            move_direction = "UP" if spot_move > 0 else "DOWN"
            correct = (rr > 0 and spot_move > 0) or (rr < 0 and spot_move < 0)
            verdict = "CORRECT" if correct else "WRONG"
            print(f"  => BTC moved {move_direction} {abs(spot_move):.1f}%  "
                  f"RR was {rr_direction}  -> {verdict}")
        except Exception as e:
            print(f"ERR: {e}")

        # ── 4. Plot IV smile ────────────────────────────────────────────
        _plot_iv_smile(calls, puts, rr, best_call, best_put)

    finally:
        await client.close()


def _plot_iv_smile(
    calls: list[dict], puts: list[dict],
    rr: float,
    best_call: dict, best_put: dict,
) -> None:
    """Plot IV across strikes, with markers for the 25-delta strikes."""
    PLOTS_DIR.mkdir(parents=True, exist_ok=True)

    plt.style.use("dark_background")
    C = {
        "grid": "#2a2a2a", "call": "#3b82f6", "put": "#ef4444",
        "text": "#e5e7eb", "muted": "#9ca3af", "accent": "#f59e0b",
        "pos": "#22c55e", "neg": "#ef4444",
    }

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 10), facecolor="#0d0d0d")

    # ── Top panel: IV Smile ─────────────────────────────────────────────
    ax1.set_facecolor("#0d0d0d")

    calls_sorted = sorted(calls, key=lambda r: r["strike"])
    puts_sorted = sorted(puts, key=lambda r: r["strike"])
    call_strikes = [r["strike"] for r in calls_sorted]
    call_ivs = [r["iv_pct"] for r in calls_sorted]
    put_strikes = [r["strike"] for r in puts_sorted]
    put_ivs = [r["iv_pct"] for r in puts_sorted]

    ax1.plot(call_strikes, call_ivs, "-", color=C["call"], linewidth=2, alpha=0.7)
    ax1.plot(call_strikes, call_ivs, "o", color=C["call"], markersize=10, zorder=5, label="Call IV")
    ax1.plot(put_strikes, put_ivs, "--", color=C["put"], linewidth=2, alpha=0.7)
    ax1.plot(put_strikes, put_ivs, "s", color=C["put"], markersize=10, zorder=5, label="Put IV")

    # Annotate IV values on each point
    for s, iv in zip(call_strikes, call_ivs):
        ax1.annotate(f"{iv:.1f}%", (s, iv), textcoords="offset points",
                     xytext=(0, 12), ha="center", fontsize=8, color=C["call"],
                     fontweight="bold")
    for s, iv in zip(put_strikes, put_ivs):
        ax1.annotate(f"{iv:.1f}%", (s, iv), textcoords="offset points",
                     xytext=(0, 12), ha="center", fontsize=8, color=C["put"],
                     fontweight="bold")

    # Highlight 25-delta strikes
    ax1.axvline(best_call["strike"], color=C["call"], linestyle="--", alpha=0.4, linewidth=1.5)
    ax1.axvline(best_put["strike"], color=C["put"], linestyle="--", alpha=0.4, linewidth=1.5)
    ax1.scatter([best_call["strike"]], [best_call["iv_pct"]],
                color=C["call"], s=200, marker="*", zorder=10, edgecolors="white", linewidth=1)
    ax1.scatter([best_put["strike"]], [best_put["iv_pct"]],
                color=C["put"], s=200, marker="*", zorder=10, edgecolors="white", linewidth=1)

    # Spot line
    ax1.axvline(SPOT_USD, color=C["accent"], linestyle=":", alpha=0.6, label=f"Spot ${SPOT_USD:,.0f}")

    ax1.set_xlabel("Strike (USD)", color=C["text"])
    ax1.set_ylabel("Implied Volatility (%)", color=C["text"])
    ax1.set_title(f"BTC IV Smile — {TARGET_DATE.strftime('%Y-%m-%d')} (exp {EXPIRY.strftime('%d%b%y')})",
                  color=C["text"], fontweight="bold", fontsize=13)
    ax1.tick_params(colors=C["muted"])
    ax1.grid(True, color=C["grid"], linewidth=0.3)
    ax1.legend(loc="best", facecolor="#1a1a1a", edgecolor="none", labelcolor=C["text"])

    # ── Bottom panel: RR bar ────────────────────────────────────────────
    ax2.set_facecolor("#0d0d0d")
    rr_color = C["pos"] if rr > 0 else C["neg"]
    ax2.bar(["Risk Reversal"], [rr], color=rr_color, alpha=0.8, width=0.4)
    ax2.axhline(0, color="#ffffff", linewidth=0.5, alpha=0.3)
    ax2.set_ylabel("RR (%)", color=C["text"])
    ax2.set_title(f"RR = {rr:+.2f}%  ({'BULLISH' if rr > 0 else 'BEARISH'})",
                  color=rr_color, fontweight="bold", fontsize=13)
    ax2.tick_params(colors=C["muted"])
    ax2.grid(True, color=C["grid"], linewidth=0.3, axis="y")

    # Annotation
    info_text = (
        f"25d Call: strike=${best_call['strike']:,}  IV={best_call['iv_pct']:.1f}%  Δ={best_call['delta']:.3f}\n"
        f"25d Put:  strike=${best_put['strike']:,}  IV={best_put['iv_pct']:.1f}%  Δ={best_put['delta']:.3f}\n"
        f"Spot: ${SPOT_USD:,.0f}  Tenor: {T_YEARS:.1f}y"
    )
    ax2.text(0.02, 0.95, info_text, transform=ax2.transAxes, fontsize=9,
             color=C["muted"], va="top",
             bbox=dict(boxstyle="round,pad=0.4", facecolor="#1a1a1a", edgecolor=C["grid"]))

    fig.suptitle(f"Historical RR Validation — {TARGET_DATE.strftime('%Y-%m-%d')} → {EXPIRY.strftime('%Y-%m-%d')}",
                 fontsize=11, color=C["muted"], y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.96])

    filename = f"rr_historical_20260401.png"
    filepath = PLOTS_DIR / filename
    fig.savefig(filepath, dpi=150, bbox_inches="tight", facecolor="#0d0d0d")
    plt.close(fig)
    print(f"\n  Plot saved: {filepath}")


if __name__ == "__main__":
    asyncio.run(main())
