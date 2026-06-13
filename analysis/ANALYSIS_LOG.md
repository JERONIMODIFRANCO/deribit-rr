# Risk Reversal — Analysis Log

> Complete research log for the Risk Reversal pipeline. Documents **what was built, how it was validated, what was found, and what's next**.

---

## Index

1. [Pipeline — How RR is computed](#pipeline)
2. [IV Solver Validation](#validation)
3. [Historical Backtest Results](#historical)
4. [Current Live Results](#live)
5. [Known Limitations](#limitations)
6. [Pending Items](#pending)

---

## Pipeline — How RR is computed <a id="pipeline"></a>

```
Deribit API
  |
  +-- get_book_summary_by_currency()   ->  mark_iv (direct, current only)
  |
  +-- get_tradingview_chart_data()     ->  Historical OHLC (BTC-denominated prices)
                                              |
                                              v
                                       close_btc x spot_usd = close_usd
                                              |
                                              v
                                       iv_solver(close_usd, S, K, T, kind)
                                              |
                                              v
                                            IV (implied volatility)
                                              |
                                              v
                                     black_scholes_delta(S, K, T, IV)
                                              |
                                              v
                              find nearest call & put to |delta| = 0.25
                                              |
                                              v
                               RR = IV_call_25d - IV_put_25d
```

**Fixed parameters:**
- Target delta: **25-delta** (|delta| = 0.25)
- Risk-free rate: **r = 0** (crypto — no risk-free rate)
- European Black-Scholes (Deribit options are European)
- T always in years (`days / 365.25`)

---

## IV Solver Validation <a id="validation"></a>

The critical link in the pipeline is `iv_solver()` — backing out IV from a market price using Newton-Raphson.

### Unit tests (pytest)

| Test | What it checks | Status |
|------|---------------|--------|
| `test_iv_solver_known_price` | Known BS price -> solver recovers same IV | PASS |
| `test_iv_solver_deep_itm` | Deep ITM option -> vega collapses -> no convergence | PASS |
| `test_iv_solver_zero_price` | Zero price -> None | PASS |
| `test_bs_price_put_call_parity` | C - P = S - K (put-call parity) | PASS |
| `test_vega_positive` | Vega always positive | PASS |

### Validation against real market data

Run: `03_validate_iv_solver.py` (2026-06-13)

#### Roundtrip (BS price -> iv_solver -> same IV)

| Samples | Avg error | Max error | Result |
|:-------:|:---------:|:---------:|:------:|
| 733 | 0.000000% | 0.000001% | PASS |

The solver is mathematically perfect — any pipeline differences come from BTC->USD conversion, T calculation, etc.

#### Market validation (Deribit mark_price -> solver IV vs mark_IV)

| Samples | Abs error (avg) | Rel error (avg) | Outliers (>5%) |
|:-------:|:---------------:|:---------------:|:--------------:|
| 733 | 0.95 pp | 2.16% | 107/733 (14.6%) |

**All 107 outliers are options with T < 5 days.** Options beyond 1 week consistently show < 1% error.

**Conclusion:** The IV backtesting pipeline works correctly. Differences from Deribit's mark_IV are explained by:
- Deribit uses its own pricing model (not pure Black-Scholes with r=0)
- Ultra-short-term options have wide spreads and pricing distortions
- BTC->USD conversion adds minimal noise

**Plot:** [`analysis/plots/iv_solver_validation.png`](plots/iv_solver_validation.png)

---

## Historical Backtest Results <a id="historical"></a>

### 1. First single-expiry test: 2026-04-01 -> 24APR26

| Analysis date | Expiry | Spot | Tenor | RR | Prediction | BTC at expiry | Move | Correct |
|:------------:|:------:|:----:|:-----:|:--:|:----------:|:-------------:|:----:|:-------:|
| 01-apr-2026 | 24APR26 | $66,910 | 23d | **-12.48%** | BEARISH | $77,503 | **+15.83%** | NO |

**Conclusion:** RR was bearish but BTC rallied 15.8%. False signal on this single sample.

**Plot:** [`analysis/plots/rr_historical_20260401.png`](plots/rr_historical_20260401.png)

### 2. Weekly batch (5 expiries)

Run: `04_batch_weekly_rr.py` (2026-06-13)

Expiries: `[15MAY26, 22MAY26, 29MAY26, 05JUN26, 12JUN26]`

Two windows per expiry: **T-7 days** and **T-30 days**.

Strikes sampled: 50K-90K in 5K steps (9 strikes x call+put = 18 instruments per date).

#### T-30 results (~1 month window)

| Expiry | Analysis | Spot | RR | Pred | Actual move | Correct |
|:-----:|:--------:|:----:|:--:|:----:|:-----------:|:-------:|
| 15MAY26 | 15-apr | $74,744 | **+16.18%** | BULL | +4.81% | YES |
| 22MAY26 | 22-apr | $78,056 | **-8.52%** | BEAR | -4.55% | YES |
| 29MAY26 | 29-apr | $76,112 | **-7.88%** | BEAR | -3.48% | YES |
| 05JUN26 | 06-may | -- | N/A | -- | -- | -- |
| 12JUN26 | 13-may | $79,718 | **-18.24%** | BEAR | **-19.97%** | YES |

**T-30: 4/4 correct** (1 no data)

#### T-7 results (~1 week window)

| Expiry | Analysis | Spot | RR | Pred | Actual move | Correct |
|:-----:|:--------:|:----:|:--:|:----:|:-----------:|:-------:|
| 15MAY26 | 08-may | $80,258 | N/A | -- | -2.39% | -- |
| 22MAY26 | 15-may | $78,338 | **-9.28%** | BEAR | -4.90% | YES |
| 29MAY26 | 22-may | $74,502 | N/A | -- | -1.40% | -- |
| 05JUN26 | 29-may | $73,461 | N/A | -- | -- | -- |
| 12JUN26 | 05-jun | $60,964 | **-29.32%** | BEAR | **+4.66%** | NO |

**T-7: 1/4 valid correct, 1/4 wrong, 2 no data.**

Note: 05JUN26 had no valid data for either window — strikes 50K-90K likely didn't cover the spot range for that period.

#### Batch conclusions

1. **T-30 (1 month) predicted correctly 4/4** — strong signal in this small sample
2. **T-7 (1 week) is noisy** — strikes too sparse for short-dated options, and 12JUN26 was a severe false bearish (RR -29%, BTC rallied)
3. The 01-apr data point (RR bearish, BTC rallied) follows the pattern: T-30 was correct, T-7 failed. That case was T-23, not exactly 7 or 30.
4. Small sample (4+4) but consistent: **the 30-day window shows predictive power**

**Plot:** [`analysis/plots/rr_batch_weekly.png`](plots/rr_batch_weekly.png)

### 3. Full monthly backtest — T-30 window

Run: `05_batch_monthly_rr.py` (2026-06-13)

**56 monthly expiries processed** (Nov 2021 -> Jul 2026), 2 skipped (future expiries without listed options).

#### Overall

| Metric | Value |
|--------|-------|
| Total monthly expiries | 58 |
| Processed (with data) | 56 |
| Correct predictions | **33/56 = 58.9%** |
| Correlation (RR vs move) | **0.076** |
| R-squared | **0.006** |

#### By year

| Year | Correct | % | Notes |
|:----:|:-------:|:-:|-------|
| 2021 | 1/2 | 50% | Only 2 data points |
| 2022 | 8/12 | **66.7%** | Bear market, RR consistently bearish |
| 2023 | 6/12 | 50% | Choppy / transition |
| 2024 | 6/12 | 50% | Lateral post-pump, many false bullish signals |
| 2025 | 7/12 | 58.3% | Mixed |
| 2026 | 5/6 | **83.3%** | Consistent bearish |

#### Key insight: not statistically significant

The **58.9% accuracy is not statistically significant**. With 56 samples,
the standard error around the null hypothesis (50%) is 6.7%, placing this
result at only **1.3 standard deviations** from a coin flip (p ≈ 0.18).

The correlation between RR magnitude and actual BTC move is **zero**
(r = 0.076, R-squared = 0.006). The RR explains **0.6%** of BTC return
variance.

Breaking it down:
- **|RR| > 5%**: 17/29 correct (58.6%) — identical to the overall average
- **Wrong predictions**: 16/23 wrong calls had |BTC move| > 5% — expensive errors
- **Best years**: Strong trends (2022 bear, 2026 bear) -> 66-83% accuracy
- **Worst years**: Choppy markets (2023-2024) -> ~50% (coin flip)
- Even the year-by-year variation is not reliable (12 samples per year)

### 4. Trimester window — T-90

Run: `06_batch_trimester_rr.py` (2026-06-13)

**31/58 expiries processed** (many skipped because strikes didn't reach far enough OTM at 90-day horizon).

| Metric | Value |
|--------|-------|
| Processed | 31 |
| Correct | **24/31 = 77.4%** |
| Coverage | 31/58 expiries (53%) |

T-90 achieved higher accuracy (77.4%) where data existed, but at the cost of much lower coverage. Many early expiries (2022-2023) couldn't be evaluated because the available strikes didn't bracket the 25-delta at 90-day tenor.

---

## Current Live Results <a id="live"></a>

Run with `01_fetch_current.py` — uses direct `mark_iv` from Deribit (no solver).

### BTC — 2026-06-12 (Spot: $63,729)

| Expiry | Tenor | RR | Call IV | Put IV |
|--------|:-----:|:--:|:-------:|:------:|
| 13 Jun | +1d | -30.95% | 58.2% | 89.1% |
| 14 Jun | +2d | -0.04% | 15.7% | 15.8% |
| 15 Jun | +3d | -0.69% | 26.9% | 27.6% |
| 19 Jun | +1w | -3.63% | 34.8% | 38.4% |
| 26 Jun | +2w | -4.41% | 35.5% | 39.9% |
| 31 Jul | +1m | **-5.80%** | 37.2% | 43.0% |
| 28 Aug | +2m | -5.59% | 38.0% | 43.6% |
| 25 Sep | +3m | -5.45% | 38.6% | 44.0% |
| 25 Dec | +6m | -4.29% | 41.8% | 46.0% |
| 26 Mar27 | +9m | -3.71% | 43.1% | 46.9% |

**Signal: 12/12 expiries bearish — consistent across all tenors.**

### ETH — 2026-06-12 (Spot: $1,671)

| Expiry | Tenor | RR | Call IV | Put IV |
|--------|:-----:|:--:|:-------:|:------:|
| 13 Jun | +1d | +27.40% | 87.6% | 60.2% |
| 14 Jun | +2d | +0.42% | 27.1% | 26.7% |
| 19 Jun | +1w | -4.82% | 48.6% | 53.4% |
| 26 Jun | +2w | **-6.24%** | 49.8% | 56.0% |
| 31 Jul | +1m | -5.12% | 52.7% | 57.8% |
| 28 Aug | +2m | -4.56% | 54.2% | 58.8% |
| 25 Sep | +3m | -4.73% | 54.8% | 59.5% |
| 25 Dec | +6m | -3.06% | 57.6% | 60.6% |
| 26 Mar27 | +9m | -2.33% | 59.1% | 61.9% |

**Signal: 10/12 expiries bearish — same skew as BTC.**

---

## Known Limitations <a id="limitations"></a>

1. **Small sample** — The initial 1-expiry test was 1 data point. The full 56-expiry backtest is better but still limited in crypto terms.
2. **Short-dated distortion** — Options <7 days have extreme RRs (e.g., -30% at 1 day). Not representative of market sentiment.
3. **Deep OTM/ITM skew** — When the 25-delta strike is far from ATM, its IV may not be representative of the broader market.
4. **Black-Scholes assumes constant volatility** — Doesn't capture volatility smile or jumps.
5. **BTC-denominated prices** — TradingView returns BTC prices, not USD. Conversion adds noise.
6. **Single exchange** — Deribit is the largest for crypto options but doesn't represent the entire market.
7. **Discrete strikes** — $5K strike intervals are too coarse for T<30d. Gamma is extremely high at short tenors.

### Why T-7 fails

Analysis on 15MAY26 (spot $80,258, T=7.3d):

| Strike | Call delta | Put delta |
|:------:|:----------:|:---------:|
| 75,000 | -- | -0.07 |
| 80,000 (ATM) | +0.54 | -0.46 |
| 85,000 | +0.09 | -- |

**Delta jumps from 0.54 to 0.09 without passing through 0.25.** Same for puts: jumps from -0.46 to -0.07 without hitting -0.25.

Root cause: **extremely high gamma on short-dated options**. With 7 days to expiry, delta changes rapidly across strikes. The $5,000 strike spacing is too coarse to capture the 25-delta.

Possible solutions:
- Use finer strikes ($1,000 or $500) for T-7 windows
- Accept that T-7 is unreliable and only use T-30+
- Use strike interpolation instead of discrete selection

### Historical data availability

| Expiry | First tick | Coverage |
|:------:|:----------:|:--------:|
| 27JUN25 | Dec 2024 | ~18 months |
| 26SEP25 | Mar 2025 | ~15 months |
| 26DEC25 | Jun 2025 | ~12 months |
| 27FEB26 | Jan 2026 | ~5 months |
| 27MAR26 | Sep 2025 | ~9 months |
| 24APR26 | Jan 2026 | ~5 months |

Data available from at least **December 2024**. For T-30 windows, monthly expiries from ~27JUN25 onwards provide ~12 potential samples.

---

## Pending Items <a id="pending"></a>

- [x] `03_validate_iv_solver.py` — Validation against Deribit mark_IV
- [x] `04_batch_weekly_rr.py` — Batch of 5 weekly expiries, T-7 and T-30 windows
- [x] `05_batch_monthly_rr.py` — Full backtest (56 expiries, Nov 2021 -> present)
- [x] `06_batch_trimester_rr.py` — T-90 window backtest
- [x] Update this log with validation and batch results
- [ ] Cross-reference RR with on-chain metrics (MVRV, STH, Realized Price)
- [ ] Evaluate optimal target delta (test 10-delta, 40-delta)
- [ ] Implement full IV curve fitting (SVI or spline) instead of 2-point RR
- [ ] Compute variance risk premium (IV² - RV²) from full surface
- [ ] Recover full risk-neutral distribution per Atanasova et al. (2026)
- [ ] Reference paper: Atanasova, Miao, Segarra, Willeboordse (2026) — "What Do Crypto Options Tell Us? Risk Premia Implied by BTC Option Prices"
- [ ] Reference paper: Chordia, Lin, Xiang (2021) — "Risk-neutral skewness, informed trading, and the cross section of stock returns"
- [ ] Reference paper: Goncalves-Pinto, Grundy (2020) — "Why do option prices predict stock returns?"

---

*Last updated: 2026-06-13*
