"""
01_fetch_current.py

Fetch current option quotes from Deribit and compute Risk Reversal for BTC and ETH.
Generates plot: RR term structure across expiries.

Usage:
    python analysis/01_fetch_current.py
    python analysis/01_fetch_current.py --currency ETH
    python analysis/01_fetch_current.py --currency BTC --no-plot
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
from pathlib import Path

import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import pandas as pd

from deribit_rr.client import DeribitClient
from deribit_rr.analyzer import compute_rr

# ── Plot style ────────────────────────────────────────────────────────────────
plt.style.use("dark_background")
C = {
    "grid": "#2a2a2a", "pos": "#22c55e", "neg": "#ef4444",
    "line": "#3b82f6", "text": "#e5e7eb", "muted": "#9ca3af",
    "accent": "#f59e0b",
}

PLOTS_DIR = Path(__file__).resolve().parent.parent / "analysis" / "plots"


def plot_rr_term_structure(snapshots: list, currency: str) -> Path:
    """Plot RR across expiries — one bar per expiry, green=positive, red=negative."""
    PLOTS_DIR.mkdir(parents=True, exist_ok=True)

    df = pd.DataFrame(
        [{"expiry": s.expiry, "rr": s.rr_value, "call_iv": s.call_iv, "put_iv": s.put_iv}
         for s in snapshots if s.rr_value is not None]
    )

    if df.empty:
        print("  No RR data to plot.")
        return PLOTS_DIR / "empty"

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(14, 10), facecolor="#0d0d0d")

    # ── Top: RR bars ──────────────────────────────────────────────────────
    ax1.set_facecolor("#0d0d0d")
    colors = [C["pos"] if v > 0 else C["neg"] for v in df["rr"]]
    bars = ax1.bar(range(len(df)), df["rr"], color=colors, alpha=0.8, width=0.6)
    ax1.axhline(0, color="#ffffff", linewidth=0.5, alpha=0.3)

    # Label each bar with expiry label + RR value
    labels = [f"{e.strftime('%b %d')}" for e in df["expiry"]]
    ax1.set_xticks(range(len(df)))
    ax1.set_xticklabels(labels, rotation=45, ha="right", fontsize=9)

    # Value annotations
    for i, (_, row) in enumerate(df.iterrows()):
        val = row["rr"]
        offset = 0.5 if val >= 0 else -2.0
        ax1.text(i, offset, f"{val:+.1f}%", ha="center", va="bottom" if val >= 0 else "top",
                 fontsize=9, fontweight="bold", color=C["text"])

    ax1.set_ylabel("Risk Reversal (%)", color=C["text"])
    ax1.set_title(f"{currency} Risk Reversal — Term Structure", color=C["text"],
                  fontweight="bold", fontsize=13)
    ax1.tick_params(colors=C["muted"])
    ax1.grid(True, color=C["grid"], linewidth=0.3, axis="y")

    # ── Bottom: Call vs Put IV ─────────────────────────────────────────────
    ax2.set_facecolor("#0d0d0d")
    x = range(len(df))
    w = 0.35
    ax2.bar([i - w/2 for i in x], df["call_iv"], w, color="#3b82f6", alpha=0.7, label="Call IV")
    ax2.bar([i + w/2 for i in x], df["put_iv"], w, color="#ef4444", alpha=0.7, label="Put IV")
    ax2.set_xticks(list(x))
    ax2.set_xticklabels(labels, rotation=45, ha="right", fontsize=9)
    ax2.set_ylabel("Implied Volatility (%)", color=C["text"])
    ax2.set_title(f"{currency} Call vs Put IV (25-delta)", color=C["text"],
                  fontweight="bold", fontsize=13)
    ax2.tick_params(colors=C["muted"])
    ax2.grid(True, color=C["grid"], linewidth=0.3, axis="y")
    ax2.legend(loc="best", facecolor="#1a1a1a", edgecolor="none",
               labelcolor=C["text"])

    fig.suptitle(f"Deribit Risk Reversal — {currency} — {datetime.now().strftime('%Y-%m-%d %H:%M')}",
                 fontsize=11, color=C["muted"], y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.96])

    filename = f"rr_{currency.lower()}_{datetime.now().strftime('%Y%m%d')}.png"
    filepath = PLOTS_DIR / filename
    fig.savefig(filepath, dpi=150, bbox_inches="tight", facecolor="#0d0d0d")
    plt.close(fig)
    print(f"\n  Plot saved: {filepath}")
    return filepath


async def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch current Deribit RR")
    parser.add_argument("--currency", default="BTC",
                        help="Currency to analyze (BTC or ETH, default: BTC)")
    parser.add_argument("--no-plot", action="store_true",
                        help="Skip plot generation")
    args = parser.parse_args()

    client = DeribitClient()
    try:
        print(f"\nFetching {args.currency} options...")
        quotes = await client.get_option_quotes(currency=args.currency)

        if not quotes:
            print("No quotes returned.")
            return

        by_expiry = len({q.expiry for q in quotes})
        print(f"  Options found: {len(quotes)} across {by_expiry} expiries")

        snapshots = compute_rr(quotes)

        if not snapshots:
            print("Could not compute RR (no options close to 25-delta)")
            return

        # ── Console output ────────────────────────────────────────────────
        print(f"\n{'=' * 90}")
        print(f"  RISK REVERSAL -- {args.currency}  (25-delta)")
        print(f"{'=' * 90}")
        print(f"\n  {'Expiry':<18} {'RR':>8} {'Call IV':>8} {'Put IV':>8}  "
              f"{'Call Strike':>12} {'Put Strike':>12}  {'C Del':>6} {'P Del':>6}  {'#C':>4} {'#P':>4}")
        print(f"  {'-'*18} {'':->8} {'':->8} {'':->8}  {'':->12} {'':->12}  {'':->6} {'':->6}  {'':->4} {'':->4}")

        for snap in snapshots:
            expiry_str = snap.expiry.strftime("%Y-%m-%d")
            rr_str = f"{snap.rr_value:+.2f}%" if snap.rr_value is not None else "  N/A  "
            call_str = f"{snap.call_iv:.1f}%" if snap.call_iv is not None else "  N/A"
            put_str = f"{snap.put_iv:.1f}%" if snap.put_iv is not None else "  N/A"
            call_strike = f"${snap.call_strike:,.0f}" if snap.call_strike else "N/A"
            put_strike = f"${snap.put_strike:,.0f}" if snap.put_strike else "N/A"
            call_d = f"{snap.call_delta:.3f}" if snap.call_delta else "N/A"
            put_d = f"{snap.put_delta:.3f}" if snap.put_delta else "N/A"
            print(f"  {expiry_str:<18} {rr_str:>8} {call_str:>8} {put_str:>8}  "
                  f"{call_strike:>12} {put_strike:>12}  {call_d:>6} {put_d:>6}  {snap.call_count:>4} {snap.put_count:>4}")

        # ── Summary ───────────────────────────────────────────────────────
        if snapshots[0].underlying_price:
            print(f"\n  {args.currency} price: ${snapshots[0].underlying_price:,.0f}")

        bullish = sum(1 for s in snapshots if s.rr_value and s.rr_value > 0)
        bearish = sum(1 for s in snapshots if s.rr_value and s.rr_value < 0)
        neutral = sum(1 for s in snapshots if s.rr_value and s.rr_value == 0)
        total = bullish + bearish + neutral
        print(f"\n  Signal: {bullish}/{total} expiries bullish, {bearish}/{total} bearish")

        # ── Plot ──────────────────────────────────────────────────────────
        if not args.no_plot:
            path = plot_rr_term_structure(snapshots, args.currency)
            print(f"  Open: {path}")

    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
