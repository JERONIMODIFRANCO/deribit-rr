"""
03_validate_iv_solver.py

Validate the IV solver against real market data from Deribit.

Two validations:
  1. Market validation: fetch current options, compare mark_iv (ground truth)
     against backteered IV from mark_price via our solver.
  2. Roundtrip validation: within our own code, BS price → iv_solver → same IV.

Usage:
    python analysis/03_validate_iv_solver.py
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import matplotlib.pyplot as plt

from deribit_rr.analyzer import (
    _black_scholes_price,
    _time_to_expiry,
    iv_solver,
)
from deribit_rr.client import DeribitClient

PLOTS_DIR = Path(__file__).resolve().parent.parent / "analysis" / "plots"

# Filter: skip options with T < this (too short = IVs are noisy)
MIN_T_YEARS = 1.0 / 365.25  # 1 day


async def main() -> None:
    client = DeribitClient()
    try:
        print(f"\n{'=' * 72}")
        print(f"  IV SOLVER VALIDATION  —  {datetime.now().strftime('%Y-%m-%d %H:%M')} UTC")
        print(f"{'=' * 72}")

        print("\n  Fetching current BTC options from Deribit...")
        quotes = await client.get_option_quotes(currency="BTC")

        if not quotes:
            print("  No quotes returned.")
            return

        print(f"  Options received: {len(quotes)}")

        # ── Separate calls and puts, filter valid entries ─────────────
        rows: list[dict] = []

        for q in quotes:
            if q.mark_iv is None or q.mark_price is None or q.underlying_price is None:
                continue

            T = _time_to_expiry(q.expiry)
            if T < MIN_T_YEARS:
                continue

            S = float(q.underlying_price)
            K = float(q.strike)
            mark_iv_dec = q.mark_iv / 100.0  # Deribit gives % (e.g. 45.0 = 45%)

            # Convert mark_price from BTC to USD
            mark_price_usd = float(q.mark_price) * S

            if mark_price_usd <= 0:
                continue

            # Backteer IV from mark_price
            backteered_iv = iv_solver(mark_price_usd, S, K, T, q.kind)

            if backteered_iv is None:
                continue

            backteered_pct = backteered_iv * 100.0

            # Error metrics
            abs_error = abs(backteered_iv - mark_iv_dec)
            rel_error_pct = (abs_error / mark_iv_dec * 100) if mark_iv_dec > 0 else 0

            rows.append({
                "instrument": q.instrument_name,
                "strike": K,
                "kind": q.kind,
                "T_days": round(T * 365.25, 1),
                "mark_iv_pct": q.mark_iv,
                "backteered_pct": round(backteered_pct, 2),
                "abs_error_pct": round(abs_error * 100, 2),
                "rel_error_pct": round(rel_error_pct, 2),
                "mark_price_btc": float(q.mark_price),
                "mark_price_usd": round(mark_price_usd, 2),
                "S": S,
            })

        # ── Print results ────────────────────────────────────────────
        if not rows:
            print("\n  No valid entries for comparison.")
            return

        print(f"\n  Options with both mark_iv and mark_price: {len(rows)}")
        print(f"\n  {'Instrument':<28} {'Strike':>8} {'Type':>5} {'T(d)':>5} "
              f"{'mark_IV':>8} {'backt_IV':>8} {'err_abs':>7} {'err_rel':>7}")
        print(f"  {'-'*28} {'-'*8} {'-'*5} {'-'*5} "
              f"{'-'*8} {'-'*8} {'-'*7} {'-'*7}")

        total_abs = 0.0
        total_rel = 0.0
        count = 0
        outliers = 0

        for r in rows:
            flag = " <--" if r["rel_error_pct"] > 5 else ""
            print(f"  {r['instrument']:<28} {r['strike']:>8,.0f} {r['kind']:>5} "
                  f"{r['T_days']:>5.1f} {r['mark_iv_pct']:>8.2f} "
                  f"{r['backteered_pct']:>8.2f} {r['abs_error_pct']:>7.2f} "
                  f"{r['rel_error_pct']:>7.2f}%{flag}")
            total_abs += r["abs_error_pct"]
            total_rel += r["rel_error_pct"]
            count += 1
            if r["rel_error_pct"] > 5:
                outliers += 1

        avg_abs = total_abs / count if count else 0
        avg_rel = total_rel / count if count else 0

        print(f"\n  {'-'*28} {'-'*8} {'-'*5} {'-'*5} "
              f"{'-'*8} {'-'*8} {'-'*7} {'-'*7}")
        print(f"  {'TOTAL':<28} {count:>8} {'':>5} {'':>5} "
              f"{'':>8} {'':>8} {avg_abs:>7.2f} {avg_rel:>7.2f}%")
        print(f"  Outliers (>5%% error): {outliers}/{count}")

        # ── Roundtrip validation ──────────────────────────────────────
        print(f"\n\n{'=' * 72}")
        print(f"  ROUNDTRIP VALIDATION  (BS price -> iv_solver)")
        print(f"{'=' * 72}")

        roundtrip_errors = []
        for r in rows:
            T = _time_to_expiry(datetime.strptime(
                r["instrument"].split("-")[1], "%d%b%y"
            ).replace(tzinfo=timezone.utc))
            # Recompute T properly
            for q in quotes:
                if q.instrument_name == r["instrument"]:
                    T = _time_to_expiry(q.expiry)
                    break

            sigma_dec = r["mark_iv_pct"] / 100.0
            bs_price = _black_scholes_price(r["kind"], r["S"], r["strike"], T, sigma_dec)
            if bs_price <= 0:
                continue

            recovered = iv_solver(bs_price, r["S"], r["strike"], T, r["kind"])
            if recovered is None:
                continue

            error_pct = abs(recovered - sigma_dec) / sigma_dec * 100
            roundtrip_errors.append(error_pct)

        if roundtrip_errors:
            avg_rt = sum(roundtrip_errors) / len(roundtrip_errors)
            max_rt = max(roundtrip_errors)
            print(f"\n  Roundtrip samples: {len(roundtrip_errors)}")
            print(f"  Average error:     {avg_rt:.6f}%")
            print(f"  Max error:         {max_rt:.6f}%")
            ok = max_rt < 0.01
            print(f"  Result:            {'PASS' if ok else 'CHECK'}")
        else:
            print("\n  No roundtrip samples.")

        # ── Plot: backteered IV vs mark_IV ────────────────────────────
        _plot_validation(rows)

    finally:
        await client.close()


def _plot_validation(rows: list[dict]) -> None:
    """Scatter plot: backteered IV vs mark_IV, colored by strike."""
    PLOTS_DIR.mkdir(parents=True, exist_ok=True)

    plt.style.use("dark_background")
    C = {
        "grid": "#2a2a2a", "call": "#3b82f6", "put": "#ef4444",
        "text": "#e5e7eb", "muted": "#9ca3af", "accent": "#f59e0b",
        "pos": "#22c55e",
    }

    fig, ax = plt.subplots(1, 1, figsize=(10, 8), facecolor="#0d0d0d")
    ax.set_facecolor("#0d0d0d")

    calls = [r for r in rows if r["kind"] == "call"]
    puts = [r for r in rows if r["kind"] == "put"]

    # Scatter: backteered vs mark
    ax.scatter([r["mark_iv_pct"] for r in calls],
               [r["backteered_pct"] for r in calls],
               c=C["call"], label="Calls", alpha=0.7, s=30)
    ax.scatter([r["mark_iv_pct"] for r in puts],
               [r["backteered_pct"] for r in puts],
               c=C["put"], label="Puts", alpha=0.7, s=30)

    # Identity line (y=x)
    all_ivs = [r["mark_iv_pct"] for r in rows] + [r["backteered_pct"] for r in rows]
    lo, hi = min(all_ivs), max(all_ivs)
    margin = max(5, (hi - lo) * 0.1)
    ax.plot([lo - margin, hi + margin], [lo - margin, hi + margin],
            "--", color=C["muted"], alpha=0.4, linewidth=1, label="y=x (perfect)")

    ax.set_xlabel("mark_IV (Deribit direct, %)", color=C["text"])
    ax.set_ylabel("backteered IV (solver from mark_price, %)", color=C["text"])
    ax.set_title("IV Solver Validation — Backteered vs Mark IV", color=C["text"],
                 fontweight="bold", fontsize=13)
    ax.tick_params(colors=C["muted"])
    ax.grid(True, color=C["grid"], linewidth=0.3)
    ax.legend(loc="best", facecolor="#1a1a1a", edgecolor="none", labelcolor=C["text"])

    # Annotate stats
    errors_pct = [abs(r["backteered_pct"] - r["mark_iv_pct"]) for r in rows]
    avg_err = sum(errors_pct) / len(errors_pct)
    max_err = max(errors_pct)
    info = f"n={len(rows)}  avg_error={avg_err:.2f}pp  max_error={max_err:.2f}pp"
    ax.text(0.02, 0.97, info, transform=ax.transAxes, fontsize=9,
            color=C["muted"], va="top",
            bbox=dict(boxstyle="round,pad=0.4", facecolor="#1a1a1a", edgecolor=C["grid"]))

    fig.tight_layout()
    filename = "iv_solver_validation.png"
    filepath = PLOTS_DIR / filename
    fig.savefig(filepath, dpi=150, bbox_inches="tight", facecolor="#0d0d0d")
    plt.close(fig)
    print(f"\n  Plot saved: {filepath}")


if __name__ == "__main__":
    asyncio.run(main())
