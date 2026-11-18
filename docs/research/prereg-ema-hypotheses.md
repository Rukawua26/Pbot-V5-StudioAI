# Pre-registration: EMA/candle hypotheses (offline)

Status: REGISTERED before any result was observed. Do not edit rules, parameters or criteria
after running. A change requires a new registration with a new id; the old result stays recorded.

Source: strategy notes supplied by the user (EMA 3/9/20/50/200, "Ley Quero", tercios, Bollinger,
SAR, "autocorreccion de la vela"). Only the two falsifiable claims below are tested. Parameters are
taken from the source or fixed here; no parameter is optimized.

## Data
- `data/ttf_backtest/<SYMBOL>-1m-YYYY-MM.csv`, symbols ADA, BNB, BTC, DOGE, ETH, LINK, SOL, XRP.
- Common full range 2025-05 .. 2026-09. Partial months excluded.
- Higher timeframes are resampled from closed 1m candles only.

## Splits (chronological, fixed)
- Explore: 2025-05 .. 2026-02 (10 months).
- Validate: 2026-03 .. 2026-06 (4 months).
- Holdout: 2026-07 .. 2026-09 (3 months). Run exactly once, only for hypotheses that pass
  Validate, and only by explicit decision. Never used to tune.

## Costs and execution (fixed)
- Fee 0.05% per side, slippage 0.05% per side, entries at the open of the candle after the
  signal (H1) or at the candle open itself when the rule uses only prior candles (H2).
- If SL and TP are touched in the same 1m candle, the exit is SL.
- One position per symbol at a time. Results in R (multiples of initial risk), net of costs.

## H1 - Reversion to EMA20 after a Bollinger extreme ("Ley Quero" made testable)
- Timeframe: 5m closed candles.
- Signal: close > upper Bollinger(20, 2.0) -> SELL; close < lower Bollinger(20, 2.0) -> BUY.
- Entry: open of next 5m candle (+ slippage).
- TP: EMA20 value at the signal candle close. SL: entry +/- the same distance (1:1 geometry).
  Skip the signal if the distance to EMA20 is below 0.2% of price (costs dominate).
- Timeout: 12 candles (60 min); exit at that candle close.
- Claim tested: price returns to EMA20 more often than geometry + costs require.

## H2 - Candle 50% "autocorreccion"
- Timeframe: 1h closed candles.
- At the open of candle t: mid = (high[t-1] + low[t-1]) / 2.
  open[t] > mid -> BUY, TP = high[t-1], SL = low[t-1].
  open[t] < mid -> SELL, TP = low[t-1], SL = high[t-1]. open[t] == mid -> no trade.
  Skip if open[t] is already beyond the TP level or the SL level.
- Timeout: end of candle t; exit at its close.
- Claim tested: opening above (below) the prior midpoint leads to the prior high (low) first.

## Baseline
- Same events, same entry time and same exit geometry, direction chosen by a seeded coin flip
  (seed 20261103). A hypothesis must beat its own baseline.

## Acceptance criteria (Validate split; 2 hypotheses -> Bonferroni)
1. At least 100 trades in Validate.
2. Net expectancy in R > 0 with the lower bound of a 97.5% one-sided bootstrap CI > 0
   (10,000 resamples, seed 20261103).
3. Expectancy above its baseline in the same split.
4. Same sign of expectancy in at least 6 of 8 symbols.
5. Explore and Validate expectancies have the same sign.
Holdout (once): expectancy > 0 and profit factor > 1.1. Failing Holdout rejects the hypothesis.

## Disposition
Only a hypothesis passing Holdout may become a SHADOW experiment, one at a time, default off,
with its own test-first implementation. Everything else is recorded as rejected.

## Results (2026-11-03, tools/hypothesis_backtest.py; recorded, rules unchanged)

Rerun after a tool defect fix (verifier finding): the coin-flip baseline's exit used to gate the
next hypothesis event, so the coin changed the hypothesis sample. Only the hypothesis book now
gates events. Baseline is a paired counterfactual, not an executable single-position book.
R3 rerun corrects attribution: gross uses raw prices; cost includes fees AND slippage.
Net, samples and gates are unchanged. Earlier cost attribution is superseded.

| Metric | Explore H1 | Explore H2 | Validate H1 | Validate H2 |
|---|---:|---:|---:|---:|
| Trades | 36396 | 51038 | 13768 | 20685 |
| Winrate % | 40.57 | 30.37 | 39.15 | 26.01 |
| Expectancy R (net) | -0.4449 | -0.3486 | -0.4912 | -0.3918 |
| Gross expectancy R (before fees + slippage) | 0.0008 | -0.0109 | 0.0052 | 0.0066 |
| Avg cost R (fees + slippage) | 0.446 | 0.338 | 0.496 | 0.398 |
| 97.5% bootstrap lower bound R | -0.4543 | -0.3535 | -0.5060 | -0.3995 |
| Profit factor | 0.338 | 0.142 | 0.290 | 0.102 |
| Baseline (coin flip) expectancy R | -0.4438 | -0.3371 | -0.4868 | -0.3988 |
| Negative symbols | 8/8 | 8/8 | 8/8 | 8/8 |

Disposition: H1 and H2 REJECTED (criterion 2 fails in Validate). Holdout not used.
Validate H2 is slightly ABOVE its baseline (-0.3918 vs -0.3988R), both negative;
H1 is below its baseline. Rejection is from criterion 2, not a coin-flip comparison.
Gross is near zero; fees plus slippage (~0.34-0.50R/trade) dominate the net losses.
