# deribit-rr

**Can option-implied Risk Reversals predict Bitcoin direction?**

Systematic backtest of the Risk Reversal (RR) signal across 4.5 years of
BTC option data from Deribit. RR = IV(call 25-delta) − IV(put 25-delta).

A positive RR means calls are more expensive than puts (bullish skew),
negative means puts are more expensive (bearish skew).

**Key Result:** The 58.9% accuracy is **not statistically significant**
(p ≈ 0.18, z = 1.33σ from 50%). Correlation with magnitude is **zero**
(r = 0.076, R² ≈ 0.006). The RR signal is effectively noise for directional
BTC prediction at this sample size.

---

## Pipeline

```
Deribit API
  |
  +-- get_tradingview_chart_data()     ->  Historical OHLC (BTC prices)
  |                                           |
  |                                    close_btc x spot_usd = close_usd
  |                                           |
  +-- iv_solver(price, S, K, T, kind)  ->  IV via Newton-Raphson
  |                                           |
  |                                    black_scholes_delta(S, K, T, IV)
  |                                           |
  +-- interpolate to target delta       ->  find exact 25-delta call & put
  |                                           |
  +-- RR = IV_call_25d - IV_put_25d     ->  signal direction

Parameters: European BS, r=0, T in years, 25-delta target.
Strike interpolation: linear between the two strikes bracketing target delta.
```

## Methodology

1. **Fetch historical data** for each monthly BTC option expiry
2. **Back out implied volatility** from market prices using Newton-Raphson
   (validated: roundtrip error 0.000001%, vs Deribit mark_IV avg error 2.16%)
3. **Compute Black-Scholes delta** for each option at the analysis date
4. **Interpolate** between strikes to find the exact 25-delta call & put
5. **RR = call IV − put IV** — positive = bullish skew, negative = bearish
6. **Compare** RR sign vs actual BTC return from analysis date to expiry

## Validation

| Test | Result |
|------|--------|
| IV solver roundtrip (BS price → IV → same price) | Error: **0.000001%** |
| IV solver vs Deribit mark_IV (733 samples) | Avg error: **2.16%** |
| Outliers (>5% error) | All are options with T < 5 days |
| Put-Call parity | PASS |
| Vega always positive | PASS |
| Unit tests | **13/13 pass** |

## Key Findings

| Window | Expiries | Correct | Accuracy |
|--------|:--------:|:-------:|:--------:|
| **T-30** (1 month) | 56 | 33 | **58.9%** |
| **T-90** (3 months) | 31 | 24 | **77.4%** |
| T-7 (1 week) | — | — | Unreliable (gamma too high) |

**By year (T-30):**
| Year | Accuracy | Market regime |
|:----:|:--------:|---------------|
| 2022 | **66.7%** | Bear market (consistent bearish RR) |
| 2023 | 50.0% | Choppy / transition |
| 2024 | 50.0% | Post-pump consolidation |
| 2025 | 58.3% | Mixed |
| 2026 | **83.3%** | Consistent bearish |

**Critical insight:** The 58.9% accuracy is **not statistically significant**
— with 56 samples, the standard error around 50% is 6.7%, placing this
result at only **1.3 standard deviations** from a coin flip (p ≈ 0.18).

Even more telling: the correlation between RR magnitude and actual BTC move
is **0.076** (R² ≈ 0.006). The RR explains **0.6% of the variance** in BTC
returns. Higher |RR| values don't produce more accurate predictions (|RR| > 5%:
58.6% accurate — identical to the overall average).

RR appears to work better in strong trends (2022 bear, 2026 bear) and
degrades to coin-flip in choppy markets (2023-2024), but even this pattern
may be noise given the small sample per year (12 expiries).

## Structure

```
src/deribit_rr/
  client.py    — Deribit API wrapper (public, no auth)
  analyzer.py  — Black-Scholes pricing, IV solver, RR computation

analysis/
  01_fetch_current.py        — Live RR term structure (BTC/ETH)
  02_fetch_historical_rr.py  — Single-expiry deep dive
  03_validate_iv_solver.py   — IV solver validation vs market
  04_batch_weekly_rr.py      — Weekly expiry comparison
  05_batch_monthly_rr.py     — Full backtest (56 expiries)
  06_batch_trimester_rr.py   — T-90 window backtest
  ANALYSIS_LOG.md            — Complete research log

tests/
  test_analyzer.py           — 13 unit tests

plots/                       — Generated visualizations
```

## Quick Start

```bash
git clone https://github.com/yourname/deribit-rr
cd deribit-rr
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"

python analysis/01_fetch_current.py           # Live RR snapshot
python analysis/05_batch_monthly_rr.py        # Full backtest
python analysis/03_validate_iv_solver.py      # Validation
```

## Stack

Python 3.12+ | `httpx` | `matplotlib` | `pytest` | Black-Scholes (no scipy)

## What's Next

The simple 25-delta RR showed no predictive power, but academic research on
**equities** consistently finds option-implied skew predicts returns. The gap
suggests the signal requires a more sophisticated extraction.

**Promising directions from the literature:**

1. **Full risk-neutral distribution** — Atanasova et al. (2026) recover
   the entire risk-neutral return distribution from BTC options and find
   that higher-order moments (variance risk premium, vol-of-vol) predict
   BTC excess returns across multiple horizons, outperforming sentiment
   and equity-style predictors. The simple 25-delta snapshot discards most
   of this information.

2. **Risk-neutral skewness** — Chordia, Lin, Xiang (2021) show that
   risk-neutral skewness predicts stock returns in the cross-section.
   Recovering skewness from the full IV smile (not just two points) may
   capture the predictive signal our 25-delta RR misses.

3. **Option-implied factor models** — Goncalves-Pinto, Grundy (2020)
   demonstrate that option prices predict stock returns through price
   pressure mechanisms. Extending this framework to crypto could reveal
   market microstructure effects unique to Deribit.

4. **Variance risk premium** — Multiple studies (including Atanasova 2026)
   find that the gap between implied and realized variance carries
   predictive power independent of skew.

5. **Shorter-dated options with finer strikes** — The T-7 window failed
   due to gamma, but Atanasova et al. handle short tenors through
   nonparametric smoothing. Using tick-level data and strike interpolation
   could salvage the short-term signal.

**Next practical steps:**
- Implement full IV curve fitting (SVI or spline) instead of 2-point RR
- Compute variance risk premium (IV² − RV²) from the full surface
- Cross-reference RR with on-chain metrics (MVRV, STH cost basis)

## References

- Atanasova, Miao, Segarra, Willeboordse (2026) — *"What Do Crypto Options Tell Us? Risk Premia Implied by BTC Option Prices"*
- Chordia, Lin, Xiang (2021) — *"Risk-neutral skewness, informed trading, and the cross section of stock returns"*
- Goncalves-Pinto, Grundy (2020) — *"Why do option prices predict stock returns?"*
- Neuhierl, Tang, Varneskov (2026) — *"Do Option Characteristics Predict the Underlying Stock Returns in the Cross-Section?"*

## License

MIT
