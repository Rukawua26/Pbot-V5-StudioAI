# Pre-registration: stop distance versus execution cost (offline)

Status: REGISTERED before any result was observed. Rules, variants and criteria are frozen; a
change needs a new registration. Results are appended below, never edited into the rules.

Motivation (measured, not assumed): on the 6 SHADOW closes of `consolidation_baseline_v3`, fees
alone cost 0.40 R per trade (0.2% round trip on notional vs HARD SL -5% of margin at 10x = 0.5% of
price). The corrected EMA backtest (prereg-ema-hypotheses.md) showed gross ~0 R and the whole loss
being execution cost. Question: for the bot's own Triple Timeframe (TTF) signals, is there gross
edge, and how much does the live HARD SL distance cost?

## Data, splits, costs (identical to prereg-ema-hypotheses.md)
- Same 8 symbols, 1m data, Explore 2025-05..2026-02, Validate 2026-03..2026-06, Holdout
  2026-07..2026-09 (single use, explicit decision only). Fee 0.05%/side, slippage 0.05%/side,
  SL first when SL and TP touch in the same 1m candle, one position per symbol.
- Signals and structural SL/TP exactly as `tools/ttf_backtest.py` reproduces the live TTF
  strategy with its current defaults. No signal parameter is changed or optimized.

## Variants (exactly three, no grid)
- A0: TTF as reproduced today (structural SL/TP, existing exits).
- A1: A0 plus a hard price stop at 0.5% from entry (live HARD SL: -5% of margin at 10x),
  effective stop = the closer of structural SL and hard stop.
- A2: A0 plus a hard price stop at 1.0% from entry (same -5% of margin at 5x).
- R = distance from entry to the effective initial stop of that variant. Report gross R from
  raw (unslipped) prices, cost R = fees + slippage, net R = gross - cost, plus the distribution of
  effective stop distance in % of price.

## Decision rules (Validate split)
1. Gross edge gate: if A0 gross expectancy in Validate is <= 0, conclude that no stop or
   leverage setting can make TTF profitable; stop distance is not the lever; no SHADOW change.
2. HARD SL cost: paired difference A2 - A1 net R per event with a 97.5% one-sided bootstrap
   (10,000 resamples, seed 20261103). Reported as information.
3. Promotion: a variant may become a SHADOW experiment only if, in Validate, it has >= 100
   trades, net expectancy > 0 with the 99.17% one-sided bootstrap lower bound > 0 (Bonferroni for
   3 variants), same sign in >= 6 of 8 symbols, same sign in Explore; then Holdout once with
   net expectancy > 0 and profit factor > 1.1. Otherwise it is recorded as rejected.
4. The full 8-symbol universe is required for any verdict; subsets are diagnostic only.

## Results

Execution attempt (incomplete; no numerical result or strategy verdict):

```bash
SNIPER_DISABLE_FILE_TELEMETRY=1 ./.venv/bin/python -m tools.stop_cost_backtest --split validate --json
```

The foreground command timed out after 1,800 seconds. Its only observed output was
`explore: ADAUSDT` on stderr. No completed Explore report, Validate report, variant statistics,
stop-distance distribution, or paired A2-A1 estimate/bound was emitted. Validate simulation was
not reached; Holdout was never requested or read. No download or runtime-state write was requested.
All eight symbols were selected by default, but the full-universe experiment did not complete.

- Rule 1 (Validate A0 gross edge): NOT EVALUATED; no conclusion about TTF gross edge.
- Rule 2 (paired A2-A1 net R and 97.5% lower bound): NOT AVAILABLE.
- Rule 3 (promotion): NOT EVALUATED; no variant is authorized for SHADOW or Holdout by this attempt.
- Rule 4 (full universe): NO COMPLETED VERDICT; this attempt supplies no complete eight-symbol result.

The requested trades, winrate, gross/cost/net R, 99.17% lower bound, profit factor and effective
stop-distance summary for A0/A1/A2 in both splits remain unavailable. This is an execution-time
limitation, not evidence that any variant passed or failed. The frozen rules above are unchanged.
A separately authorized continuation must complete Explore and Validate without reading Holdout
before numerical results and decision-rule verdicts can be appended.
