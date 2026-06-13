"""
06_batch_trimester_rr.py

Batch validate RR signal across ALL monthly BTC expiries (Nov 2021 → present)
using a T-90 (90-day) window instead of T-90.

Same logic as 05_batch_monthly_rr.py but with longer lookback. Wider strike
range to accommodate 25-delta at ~28% OTM (vs ~14% OTM for T-90).

Usage:
    python analysis/06_batch_trimester_rr.py
"""

from __future__ import annotations

import asyncio
import calendar
import json
import time
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path

import httpx
import matplotlib.pyplot as plt
import numpy as np

from deribit_rr.analyzer import _black_scholes_delta, iv_solver
from deribit_rr.client import DeribitClient

# -- Config ------------------------------------------------------------------

SECONDS_PER_YEAR = 365.25 * 24 * 60 * 60
CALL_DELAY_S = 0.2
PLOTS_DIR = Path(__file__).resolve().parent / "plots"
RESULTS_FILE = Path(__file__).resolve().parent / "batch_trimester_results.json"

STRIKE_INTERVAL = 5_000       # generate strikes at this granularity
STRIKE_MULTIPLE_MIN = 0.3     # wider range: 25-delta at ~28% OTM for T-90
STRIKE_MULTIPLE_MAX = 3.0     # up to 3x spot
TARGET_DELTA = 0.25
RATE = 0.0
MAX_TICK_AGE_DAYS = 3


def _time_between(t1: datetime, t2: datetime) -> float:
    return max((t2 - t1).total_seconds() / SECONDS_PER_YEAR, 1e-10)


def _is_last_friday(dt: datetime) -> bool:
    """Check if dt (UTC) is the last Friday of its month."""
    last_day = calendar.monthrange(dt.year, dt.month)[1]
    last_friday = max(
        day for day in range(1, last_day + 1)
        if datetime(dt.year, dt.month, day, tzinfo=timezone.utc).weekday() == 4
    )
    return dt.day == last_friday


def _monthly_expiries(start: datetime, end: datetime) -> list[datetime]:
    """Generate all last-Friday monthly expiries between start and end."""
    results = []
    cur = datetime(start.year, start.month, 1, tzinfo=timezone.utc)
    while cur <= end:
        last_day = calendar.monthrange(cur.year, cur.month)[1]
        for day in range(last_day, 0, -1):
            dt = datetime(cur.year, cur.month, day, 8, 0, tzinfo=timezone.utc)
            if dt.weekday() == 4:  # Friday
                results.append(dt)
                break
        # Next month
        if cur.month == 12:
            cur = datetime(cur.year + 1, 1, 1, tzinfo=timezone.utc)
        else:
            cur = datetime(cur.year, cur.month + 1, 1, tzinfo=timezone.utc)
    return results


def _generate_strikes(spot: float) -> list[float]:
    """Generate strike candidates at STRIKE_INTERVAL around spot.

    Returns sorted list of unique strikes.
    """
    low = int(spot * STRIKE_MULTIPLE_MIN / STRIKE_INTERVAL) * STRIKE_INTERVAL
    high = int(spot * STRIKE_MULTIPLE_MAX / STRIKE_INTERVAL) * STRIKE_INTERVAL + STRIKE_INTERVAL
    strikes = list(range(low, high + 1, STRIKE_INTERVAL))
    return [s for s in strikes if s > 0]


def _interpolate_iv(rows: list[dict], target_delta: float) -> tuple[float, float] | None:
    """Linearly interpolate IV and strike at target delta."""
    if len(rows) < 2:
        return None
    for i in range(len(rows) - 1):
        d1 = rows[i]["delta"]
        d2 = rows[i + 1]["delta"]
        if (d1 >= target_delta >= d2) or (d1 <= target_delta <= d2):
            frac = 0.0 if d2 == d1 else (target_delta - d1) / (d2 - d1)
            iv = rows[i]["iv"] + frac * (rows[i + 1]["iv"] - rows[i]["iv"])
            strike = rows[i]["strike"] + frac * (rows[i + 1]["strike"] - rows[i]["strike"])
            return iv, strike
    return None


async def fetch_spot(client: DeribitClient, date: datetime) -> float | None:
    """Fetch BTC-PERPETUAL close nearest to *date*."""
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
        target_ts = int(date.timestamp() * 1000)
        idx = min(range(len(ticks)), key=lambda i: abs(ticks[i] - target_ts))
        return float(closes[idx])
    except Exception:
        return None


async def fetch_option_price(
    client: DeribitClient, instr: str, target_ms: int, spot: float,
) -> float | None:
    """Fetch option close price in USD at the timestamp nearest to *target_ms*.

    Returns None if:
    - instrument doesn't exist (HTTP 400)
    - no data at target time
    - closest tick is too far from target
    """
    end_ms = int(time.time() * 1000)
    try:
        data = await client.get_tradingview_chart_data(
            instr, target_ms, end_timestamp=end_ms, resolution="1D",
        )
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 400:
            return None  # instrument never existed
        return None
    except Exception:
        return None

    await asyncio.sleep(CALL_DELAY_S)

    result = data.get("result", {})
    if result.get("status") != "ok":
        return None
    ticks = result.get("ticks", [])
    closes = result.get("close", [])
    if not ticks or not closes:
        return None

    idx = min(range(len(ticks)), key=lambda i: abs(ticks[i] - target_ms))
    tick_ts = ticks[idx]
    close_btc = float(closes[idx])

    age_days = abs(tick_ts - target_ms) / 86_400_000
    if age_days > MAX_TICK_AGE_DAYS:
        return None
    if close_btc <= 0:
        return None

    return close_btc * spot


async def main() -> None:
    client = DeribitClient()
    try:
        print(f"\n{'=' * 72}")
        print(f"  BATCH MONTHLY RR  --  {datetime.now().strftime('%Y-%m-%d %H:%M')} UTC")
        print(f"{'=' * 72}")

        # -- 1. Generate monthly expiries -----------------------------
        # First monthly BTC expiry: Nov 2021 (Deribit goes back this far)
        start = datetime(2021, 11, 1, tzinfo=timezone.utc)
        end = datetime.now(timezone.utc) + timedelta(days=60)

        all_expiries = _monthly_expiries(start, end)
        # Remove expiries before TV data was available (~Oct 27, 2021)
        all_expiries = [e for e in all_expiries if e >= datetime(2021, 11, 26, tzinfo=timezone.utc)]

        print(f"\n  Monthly expiries: {len(all_expiries)}  "
              f"({all_expiries[0].strftime('%Y-%m-%d')} -> {all_expiries[-1].strftime('%Y-%m-%d')})")

        # -- 2. Load previous results ---------------------------------
        results: list[dict] = []
        processed_labels: set[str] = set()
        if RESULTS_FILE.exists():
            saved = json.loads(RESULTS_FILE.read_text())
            results = saved.get("results", [])
            processed_labels = {r["exp_label"] for r in results}
            print(f"  Resuming: {len(results)} expiries already processed")

        # Track stats
        n_correct = 0
        n_total = 0
        by_year_total: Counter = Counter()
        by_year_correct: Counter = Counter()

        # -- 3. Process each expiry -----------------------------------
        for expiry in all_expiries:
            exp_label = expiry.strftime("%d%b%y").upper()
            if exp_label in processed_labels:
                continue

            t90 = expiry - timedelta(days=90)

            print(f"\n  {'-' * 70}")
            print(f"  {exp_label}  expiry={expiry.strftime('%Y-%m-%d')}  "
                  f"T-90={t90.strftime('%Y-%m-%d')}")

            # Spot at T-90
            spot = await fetch_spot(client, t90)
            if spot is None:
                print(f"  SKIP: no spot data at T-90")
                results.append({"exp_label": exp_label, "status": "skip_no_spot"})
                _save_checkpoint(results)
                continue

            # Generate strikes near spot
            all_strikes = _generate_strikes(spot)
            all_strikes.sort(key=lambda s: abs(s - spot))
            near_strikes = all_strikes[:14]  # 14 strikes: T-90 needs ~28% OTM range

            if len(near_strikes) < 2:
                print(f"  SKIP: not enough strikes near spot=${spot:,.0f}")
                results.append({"exp_label": exp_label, "status": "skip_no_strikes"})
                _save_checkpoint(results)
                continue

            # Fetch option prices in parallel
            T_years = _time_between(t90, expiry)
            t90_ms = int(t90.timestamp() * 1000)

            async def try_option(strike: float, kind: str) -> dict | None:
                side = "C" if kind == "call" else "P"
                instr = f"BTC-{exp_label}-{int(strike)}-{side}"
                price = await fetch_option_price(client, instr, t90_ms, spot)
                if price is None:
                    return None
                sigma = iv_solver(price, spot, strike, T_years, kind, RATE)
                if sigma is None:
                    return None
                delta = _black_scholes_delta(kind, spot, strike, T_years, sigma)
                return {"strike": strike, "delta": delta, "iv": sigma * 100, "kind": kind}

            # Try BOTH call and put for each nearby strike (parallel)
            tasks = []
            for strike in near_strikes:
                tasks.append(try_option(strike, "call"))
                tasks.append(try_option(strike, "put"))

            all_option_results = await asyncio.gather(*tasks)
            call_rows = [r for r in all_option_results if r and r["kind"] == "call"]
            put_rows = [r for r in all_option_results if r and r["kind"] == "put"]

            if not call_rows or not put_rows:
                print(f"  SKIP: no valid option data "
                      f"(calls={len(call_rows)}, puts={len(put_rows)})")
                results.append({"exp_label": exp_label, "status": "skip_no_data"})
                _save_checkpoint(results)
                continue

            # Sort by strike for interpolation
            call_rows.sort(key=lambda r: r["strike"])
            put_rows.sort(key=lambda r: r["strike"])

            call_25 = _interpolate_iv(call_rows, TARGET_DELTA)
            put_25 = _interpolate_iv(put_rows, -TARGET_DELTA)

            if call_25 is None or put_25 is None:
                print(f"  SKIP: 25-delta not found "
                      f"(call={'ok' if call_25 else 'N/A'}, "
                      f"put={'ok' if put_25 else 'N/A'})")
                call_str = ' | '.join(f'{r["delta"]:.3f} @ ${r["strike"]:,.0f}' for r in call_rows)
                put_str = ' | '.join(f'{r["delta"]:.3f} @ ${r["strike"]:,.0f}' for r in put_rows)
                print(f"    Call deltas: {call_str}")
                print(f"    Put deltas:  {put_str}")
                results.append({"exp_label": exp_label, "status": "skip_no_25d"})
                _save_checkpoint(results)
                continue

            call_iv, call_strike = call_25
            put_iv, put_strike = put_25
            rr = call_iv - put_iv

            # Spot at expiry
            btc_at_expiry = await fetch_spot(client, expiry)
            if btc_at_expiry is None:
                print(f"  SKIP: no spot data at expiry")
                results.append({"exp_label": exp_label, "status": "skip_no_expiry_spot"})
                _save_checkpoint(results)
                continue

            move_pct = (btc_at_expiry - spot) / spot * 100
            correct = (rr > 0 and move_pct > 0) or (rr < 0 and move_pct < 0)

            result = {
                "exp_label": exp_label,
                "expiry": expiry.isoformat(),
                "analysis_date": t90.isoformat(),
                "spot": round(spot, 2),
                "btc_at_expiry": round(btc_at_expiry, 2),
                "move_pct": round(move_pct, 2),
                "rr": round(rr, 2),
                "call_iv": round(call_iv, 2),
                "put_iv": round(put_iv, 2),
                "call_strike": round(call_strike, 2),
                "put_strike": round(put_strike, 2),
                "correct": correct,
                "n_calls": len(call_rows),
                "n_puts": len(put_rows),
                "status": "ok",
            }
            results.append(result)

            # Live stats
            n_total += 1
            if correct:
                n_correct += 1
            yr = "20" + exp_label[-2:]
            by_year_total[yr] += 1
            if correct:
                by_year_correct[yr] += 1

            pct = n_correct / n_total * 100
            pred = "BULL" if rr > 0 else "BEAR"
            print(f"  RR={rr:+.2f}%  {pred:>5}  "
                  f"${spot:,.0f} -> ${btc_at_expiry:,.0f} ({move_pct:+.2f}%)  "
                  f"Correct? {'YES' if correct else 'NO'}  "
                  f"[{n_correct}/{n_total} = {pct:.0f}%]")

            _save_checkpoint(results)

        # -- 4. Summary -----------------------------------------------
        print(f"\n\n{'=' * 72}")
        print(f"  FINAL SUMMARY")
        print(f"{'=' * 72}")

        ok_results = [r for r in results if r.get("status") == "ok"]
        total = len(ok_results)
        correct_total = sum(1 for r in ok_results if r["correct"])
        skip_count = len(results) - total
        bad_wrong = sum(1 for r in ok_results if not r["correct"] and r["move_pct"] * r["rr"] < 0 and abs(r["move_pct"]) > 2)
        good_correct = sum(1 for r in ok_results if r["correct"] and abs(r["move_pct"]) > 2)

        print(f"\n  Total monthly expiries:  {len(all_expiries)}")
        print(f"  Processed (with data):   {total}")
        print(f"  Skipped (no data):       {skip_count}")
        if total:
            print(f"  Correct predictions:    {correct_total}/{total}  ({correct_total/total*100:.1f}%)")
            print(f"  Correct (move>2%):     {good_correct}/{sum(1 for r in ok_results if abs(r['move_pct'])>2)}")
            print(f"  Wrong (move>2%):       {bad_wrong}/{sum(1 for r in ok_results if abs(r['move_pct'])>2)}")

        print(f"\n  By year:")
        for year in sorted(by_year_total.keys()):
            c = by_year_correct.get(year, 0)
            t = by_year_total[year]
            print(f"    {year}:  {c}/{t}  ({c/t*100:.1f}%)")

        if ok_results:
            _plot_results(ok_results)
            print(f"\n  Plot: {PLOTS_DIR / 'rr_batch_trimester.png'}")

        _save_checkpoint(results)
        print(f"  Results: {RESULTS_FILE}")

    finally:
        await client.close()


def _save_checkpoint(results: list[dict]) -> None:
    """Save results to checkpoint file."""
    RESULTS_FILE.write_text(json.dumps({"results": results}, indent=2))


def _plot_results(results: list[dict]) -> None:
    """Grouped bar chart: RR vs actual BTC move, one subplot per year."""
    PLOTS_DIR.mkdir(parents=True, exist_ok=True)
    plt.style.use("dark_background")
    C = {
        "grid": "#2a2a2a", "text": "#e5e7eb", "muted": "#9ca3af",
        "pos": "#22c55e", "neg": "#ef4444",
    }

    # Group by year
    by_year: dict[str, list[dict]] = {}
    for r in results:
        yr = "20" + r["exp_label"][-2:]
        by_year.setdefault(yr, []).append(r)

    years = sorted(by_year.keys())
    n_years = len(years)
    fig, axes = plt.subplots(n_years, 1, figsize=(16, 4 * n_years), facecolor="#0d0d0d")
    if n_years == 1:
        axes = [axes]

    total_ok = sum(1 for r in results if r["correct"])
    total_n = len(results)

    for ax, year in zip(axes, years):
        ax.set_facecolor("#0d0d0d")
        subset = by_year[year]

        labels = [r["exp_label"] for r in subset]
        x = np.arange(len(subset))
        w = 0.3

        rr_bars = [r["rr"] for r in subset]
        mv_bars = [r["move_pct"] for r in subset]

        rr_colors = [C["pos"] if v > 0 else C["neg"] for v in rr_bars]
        mv_colors = [C["pos"] if v > 0 else C["neg"] for v in mv_bars]

        ax.bar(x - w / 2, rr_bars, w, color=rr_colors, alpha=0.7, label="RR")
        ax.bar(x + w / 2, mv_bars, w, color=mv_colors, alpha=0.4, label="Actual move")

        ax.axhline(0, color="#ffffff", linewidth=0.5, alpha=0.3)
        ax.set_xticks(x)
        ax.set_xticklabels(labels, rotation=45, ha="right", fontsize=8)
        ax.set_ylabel("%", color=C["text"])
        yr_ok = sum(1 for r in subset if r["correct"])
        ax.set_title(f"{year}  --  {yr_ok}/{len(subset)} correct ({yr_ok/len(subset)*100:.0f}%)",
                     color=C["text"], fontweight="bold", fontsize=12)
        ax.tick_params(colors=C["muted"])
        ax.grid(True, color=C["grid"], linewidth=0.3, axis="y")
        ax.legend(loc="best", facecolor="#1a1a1a", edgecolor="none", labelcolor=C["text"])

        # Annotate OK/WRONG
        for i, r in enumerate(subset):
            top = max(rr_bars[i], mv_bars[i])
            offset = 0.5 if top > 0 else -1.5
            label = "OK" if r["correct"] else "X"
            color = C["pos"] if r["correct"] else C["neg"]
            ax.text(i, top + offset, label, ha="center", fontsize=7,
                    color=color, fontweight="bold")

    fig.suptitle(f"Monthly Risk Reversal -- T-90 Window  |  "
                 f"{total_ok}/{total_n} correct ({total_ok/total_n*100:.0f}%)",
                 fontsize=13, color=C["muted"], y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.97])
    fig.savefig(PLOTS_DIR / "rr_batch_trimester.png", dpi=150, bbox_inches="tight", facecolor="#0d0d0d")
    plt.close(fig)


if __name__ == "__main__":
    asyncio.run(main())
