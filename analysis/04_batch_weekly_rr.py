"""
04_batch_weekly_rr.py

Batch validation: compute RR for 5 weekly expiries at two windows (T-7 and T-30)
and compare with actual BTC price movement.

Expiries: 15MAY26, 22MAY26, 29MAY26, 05JUN26, 12JUN26

Usage:
    python analysis/04_batch_weekly_rr.py
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

from deribit_rr.analyzer import (
    _black_scholes_delta,
    iv_solver,
)
from deribit_rr.client import DeribitClient

# ── Config ──────────────────────────────────────────────────────────────────

# Weekly expiries (Deribit settles 08:00 UTC on Fridays)
EXPIRIES = [
    datetime(2026, 5, 15, 8, 0, tzinfo=timezone.utc),
    datetime(2026, 5, 22, 8, 0, tzinfo=timezone.utc),
    datetime(2026, 5, 29, 8, 0, tzinfo=timezone.utc),
    datetime(2026, 6, 5, 8, 0, tzinfo=timezone.utc),
    datetime(2026, 6, 12, 8, 0, tzinfo=timezone.utc),
]

# Strikes to sample (wide enough to cover 50K-90K range)
STRIKES = list(range(50_000, 95_001, 5_000))  # 50K, 55K, 60K ... 90K

WINDOWS = [
    ("T-7",  7),
    ("T-30", 30),
]

PLOTS_DIR = Path(__file__).resolve().parent.parent / "analysis" / "plots"

INSTR_TPL = "BTC-{exp}-{strike}-{side}"
SECONDS_PER_YEAR = 365.25 * 24 * 60 * 60


def _time_between(t1: datetime, t2: datetime) -> float:
    """Years between two datetimes."""
    return max((t2 - t1).total_seconds() / SECONDS_PER_YEAR, 1e-10)


async def fetch_spot(client: DeribitClient, date: datetime) -> float | None:
    """Fetch BTC-PERPETUAL close on a given date."""
    start_ms = int(date.timestamp() * 1000)
    end_ms = int(time.time() * 1000)
    try:
        data = await client.get_tradingview_chart_data(
            "BTC-PERPETUAL", start_ms, end_timestamp=end_ms, resolution="1D",
        )
        result = data.get("result", {})
        ticks = result.get("ticks", [])
        closes = result.get("close", [])
        if not ticks:
            return None
        # Find closest tick to date
        target_ts = int(date.timestamp() * 1000)
        idx = min(range(len(ticks)), key=lambda i: abs(ticks[i] - target_ts))
        return float(closes[idx])
    except Exception:
        return None


async def main() -> None:
    client = DeribitClient()
    try:
        print(f"\n{'=' * 72}")
        print(f"  BATCH WEEKLY RR  -  {datetime.now().strftime('%Y-%m-%d %H:%M')} UTC")
        print(f"{'=' * 72}")

        all_results: list[dict] = []

        for expiry in EXPIRIES:
            exp_label = expiry.strftime("%d%b%y").upper()
            print(f"\n{'-' * 72}")
            print(f"  EXPIRY: {expiry.strftime('%Y-%m-%d')} ({exp_label})")
            print(f"{'-' * 72}")

            # Fetch BTC spot at expiry for comparison
            btc_at_expiry = await fetch_spot(client, expiry)

            for win_label, win_days in WINDOWS:
                analysis_date = datetime.fromtimestamp(
                    expiry.timestamp() - win_days * 86400, tz=timezone.utc
                )
                print(f"\n  --- {win_label} (analysis: {analysis_date.strftime('%Y-%m-%d')}) ---")

                # Fetch spot on analysis date
                spot = await fetch_spot(client, analysis_date)
                if spot is None:
                    print(f"  SKIP: could not fetch spot for {analysis_date.strftime('%Y-%m-%d')}")
                    continue

                spot = round(spot, 2)
                print(f"  Spot on analysis date: ${spot:,.0f}")

                # Compute T
                T_years = _time_between(analysis_date, expiry)
                print(f"  Tenor: {T_years*365.25:.1f} days")

                # Fetch options
                start_ms = int(analysis_date.timestamp() * 1000)
                end_ms = int(time.time() * 1000)  # now — required for expired

                rows: list[dict] = []

                for strike in STRIKES:
                    for side, kind in [("C", "call"), ("P", "put")]:
                        instr = INSTR_TPL.format(
                            exp=exp_label, strike=strike, side=side,
                        )
                        try:
                            data = await client.get_tradingview_chart_data(
                                instr, start_ms, end_timestamp=end_ms, resolution="1D",
                            )
                        except Exception:
                            continue

                        result = data.get("result", {})
                        if result.get("status") != "ok":
                            continue

                        ticks = result.get("ticks", [])
                        closes_btc = result.get("close", [])
                        if not ticks or not closes_btc:
                            continue

                        target_ts = int(analysis_date.timestamp() * 1000)
                        idx = min(range(len(ticks)),
                                  key=lambda i: abs(ticks[i] - target_ts))
                        close_btc = float(closes_btc[idx])
                        if close_btc <= 0:
                            continue

                        close_usd = close_btc * spot

                        # Back out IV
                        sigma = iv_solver(close_usd, spot, float(strike), T_years, kind)
                        if sigma is None:
                            continue

                        delta = _black_scholes_delta(kind, spot, float(strike), T_years, sigma)

                        rows.append({
                            "strike": strike,
                            "kind": kind,
                            "close_btc": close_btc,
                            "close_usd": close_usd,
                            "iv": sigma,
                            "iv_pct": sigma * 100,
                            "delta": delta,
                        })

                if not rows:
                    print(f"  No valid option data for {win_label}")
                    continue

                # Find 25-delta call and put
                calls = [r for r in rows if r["kind"] == "call"]
                puts = [r for r in rows if r["kind"] == "put"]

                if not calls or not puts:
                    print(f"  Missing call or put data")
                    continue

                calls.sort(key=lambda r: abs(abs(r["delta"]) - 0.25))
                puts.sort(key=lambda r: abs(abs(r["delta"]) - 0.25))

                best_call = calls[0]
                best_put = puts[0]

                # Check if within tolerance (0.10)
                call_dist = abs(abs(best_call["delta"]) - 0.25)
                put_dist = abs(abs(best_put["delta"]) - 0.25)
                tol = 0.10

                if call_dist > tol or put_dist > tol:
                    print(f"  No 25-delta options within tolerance "
                          f"(call delta={best_call['delta']:.3f}, put delta={best_put['delta']:.3f})")
                    rr = None
                else:
                    rr = best_call["iv_pct"] - best_put["iv_pct"]

                # Compare with actual movement
                if btc_at_expiry is not None and rr is not None:
                    move_pct = (btc_at_expiry - spot) / spot * 100
                    correct = (rr > 0 and move_pct > 0) or (rr < 0 and move_pct < 0)
                else:
                    move_pct = None
                    correct = None

                result = {
                    "expiry": expiry,
                    "window": win_label,
                    "analysis_date": analysis_date,
                    "spot": spot,
                    "rr": rr,
                    "call_strike": best_call["strike"] if rr is not None else None,
                    "put_strike": best_put["strike"] if rr is not None else None,
                    "call_iv": best_call["iv_pct"] if rr is not None else None,
                    "put_iv": best_put["iv_pct"] if rr is not None else None,
                    "call_delta": best_call["delta"] if rr is not None else None,
                    "put_delta": best_put["delta"] if rr is not None else None,
                    "btc_at_expiry": btc_at_expiry,
                    "move_pct": move_pct,
                    "correct": correct,
                    "n_calls": len(calls),
                    "n_puts": len(puts),
                }
                all_results.append(result)

                # Print summary line
                rr_str = f"{rr:+.2f}%" if rr is not None else "  N/A  "
                pred = "BULLISH" if (rr is not None and rr > 0) else ("BEARISH" if rr is not None else "N/A")
                move_str = f"{move_pct:+.2f}%" if move_pct is not None else "N/A"
                ok_str = "YES" if correct else ("NO" if correct is False else "N/A")
                print(f"  RR={rr_str}  {pred:>7}  BTC: ${spot:,.0f} -> ${btc_at_expiry:,.0f} ({move_str})  Correct? {ok_str}")

        # ── Summary table ────────────────────────────────────────────
        print(f"\n\n{'=' * 72}")
        print(f"  SUMMARY")
        print(f"{'=' * 72}")
        print(f"\n  {'Expiry':<12} {'Window':>5} {'Analysis':>12} {'Spot':>8} {'RR':>8} "
              f"{'Pred':>8} {'Mov%':>8} {'OK?':>5}")
        print(f"  {'-'*12} {'-'*5} {'-'*12} {'-'*8} {'-'*8} "
              f"{'-'*8} {'-'*8} {'-'*5}")

        t7_ok = t7_total = 0
        t30_ok = t30_total = 0

        for r in all_results:
            rr_str = f"{r['rr']:+.2f}%" if r['rr'] is not None else "  N/A  "
            pred = "BULL" if (r['rr'] is not None and r['rr'] > 0) else ("BEAR" if r['rr'] is not None else "N/A")
            move_str = f"{r['move_pct']:+.2f}%" if r['move_pct'] is not None else "N/A"
            ok_str = "YES" if r['correct'] else ("NO" if r['correct'] is False else "?")

            print(f"  {r['expiry'].strftime('%d%b%y'):<12} {r['window']:>5} "
                  f"{r['analysis_date'].strftime('%d-%b'):>12} ${r['spot']:>6,.0f} "
                  f"{rr_str:>8} {pred:>8} {move_str:>8} {ok_str:>5}")

            if r['window'] == 'T-7':
                t7_total += 1
                if r['correct']:
                    t7_ok += 1
            else:
                t30_total += 1
                if r['correct']:
                    t30_ok += 1

        print(f"\n  T-7:  {t7_ok}/{t7_total} correct" if t7_total else "  T-7:  N/A")
        print(f"  T-30: {t30_ok}/{t30_total} correct" if t30_total else "  T-30: N/A")

        # ── Plot comparison ──────────────────────────────────────────
        _plot_results(all_results)

    finally:
        await client.close()


def _plot_results(results: list[dict]) -> None:
    """Bar chart: RR vs actual move for each window."""
    PLOTS_DIR.mkdir(parents=True, exist_ok=True)
    plt.style.use("dark_background")
    C = {
        "grid": "#2a2a2a", "text": "#e5e7eb", "muted": "#9ca3af",
        "pos": "#22c55e", "neg": "#ef4444", "accent": "#3b82f6",
    }

    valid = [r for r in results if r['rr'] is not None and r['move_pct'] is not None]
    if not valid:
        return

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(14, 10), facecolor="#0d0d0d")

    for ax, win in [(ax1, "T-7"), (ax2, "T-30")]:
        ax.set_facecolor("#0d0d0d")
        subset = [r for r in valid if r['window'] == win]
        if not subset:
            ax.set_title(f"{win} — No data", color=C["muted"])
            continue

        labels = [r['expiry'].strftime('%d%b') for r in subset]
        x = np.arange(len(subset))
        w = 0.3

        rr_bars = [r['rr'] for r in subset]
        mv_bars = [r['move_pct'] for r in subset]

        rr_colors = [C["pos"] if v > 0 else C["neg"] for v in rr_bars]
        mv_colors = [C["pos"] if v > 0 else C["neg"] for v in mv_bars]

        ax.bar(x - w/2, rr_bars, w, color=rr_colors, alpha=0.7, label="RR")
        ax.bar(x + w/2, mv_bars, w, color=mv_colors, alpha=0.4, label="Actual move")

        ax.axhline(0, color="#ffffff", linewidth=0.5, alpha=0.3)
        ax.set_xticks(x)
        ax.set_xticklabels(labels, rotation=45, ha="right", fontsize=9)
        ax.set_ylabel("%", color=C["text"])
        ax.set_title(f"{win} — RR vs Actual BTC Move", color=C["text"],
                     fontweight="bold", fontsize=13)
        ax.tick_params(colors=C["muted"])
        ax.grid(True, color=C["grid"], linewidth=0.3, axis="y")
        ax.legend(loc="best", facecolor="#1a1a1a", edgecolor="none", labelcolor=C["text"])

        # Annotate correctness
        for i, r in enumerate(subset):
            ok = r.get('correct')
            if ok is True:
                ax.text(i, max(rr_bars[i], mv_bars[i]) + 0.5, "OK",
                        ha="center", fontsize=8, color=C["pos"], fontweight="bold")
            elif ok is False:
                ax.text(i, max(rr_bars[i], mv_bars[i]) + 0.5, "WRONG",
                        ha="center", fontsize=8, color=C["neg"], fontweight="bold")

    fig.suptitle("Batch Weekly RR — Historical Validation",
                 fontsize=11, color=C["muted"], y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.96])

    filepath = PLOTS_DIR / "rr_batch_weekly.png"
    fig.savefig(filepath, dpi=150, bbox_inches="tight", facecolor="#0d0d0d")
    plt.close(fig)
    print(f"\n  Plot saved: {filepath}")


if __name__ == "__main__":
    asyncio.run(main())
