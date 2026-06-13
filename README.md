# deribit-rr

**Can option-implied Risk Reversals predict Bitcoin direction?**

Systematic backtest of the Risk Reversal (RR) signal across 4.5 years of
BTC option data from Deribit. RR = IV(call 25-delta) − IV(put 25-delta).

A positive RR means calls are more expensive than puts (bullish skew),
negative means puts are more expensive (bearish skew).

**Key Result:** RR predicts direction at 58.9% (T-30 window, 56 expiries)
but shows **zero correlation with magnitude** (R² ≈ 0.006).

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

**Critical insight:** The 58.9% binary accuracy is mildly above coin flip,
but the correlation between RR magnitude and actual BTC move is **0.076**
(R² ≈ 0). The signal indicates direction slightly better than chance but
tells us **nothing about magnitude**.

RR works best in strong trends (2022 bear, 2026 bear) and degrades to
coin-flip in choppy markets (2023-2024).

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

## References

- Atanasova, Miao, Segarra, Willeboordse (2026) — *"What Do Crypto Options Tell Us? Risk Premia Implied by BTC Option Prices"*
- Chordia, Lin, Xiang (2021) — *"Risk-neutral skewness, informed trading, and the cross section of stock returns"*
- Goncalves-Pinto, Grundy (2020) — *"Why do option prices predict stock returns?"*

## License

MIT
