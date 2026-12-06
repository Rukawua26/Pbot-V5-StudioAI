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

### Execution re-attempt (2026-12-06): same rules, resumable runner

The registered rules above are unchanged: same 8 symbols, same 1m data, same
Explore/Validate/Holdout splits, same fee and slippage, same three variants A0/A1/A2,
same decision rules 1-4.

Only the runner changed. The legacy command
`tools.stop_cost_backtest.py --split validate` was launched detached and deadlocked on
2026-12-06 07:12 when the machine suspended overnight (systemd logged
`Operation 'suspend' finished`); its multiprocessing pool broke, its workers sat idle at
0% CPU and it produced no output in 9 h 05 m. An engine that cannot survive a suspend is
not viable on this machine, which is switched off at night by design.

The replacement is `tools/research_pipeline.py`: it precomputes the TTF signal once per
(symbol, split), caches it as parquet and replays each variant over that table. It reuses
the legacy engine's own functions (`evaluate_ttf_signal`, `compute_exit_levels`,
`_simulate_exit`, `reserve_setup`, `OfflineParams`, `VARIANTS`) and the same hard-stop
exit hook. Its equality with the legacy engine was established trade by trade, not
assumed:

- parity gate: ADAUSDT, 2025-05 (44,640 1m candles), all three variants, compared field
  by field with tolerance 1e-9 -> A0 44, A1 45, A2 44 trades, exact match.
- timings on the same window: 294.6 s new vs 717.9 s legacy (2.44x).

Command actually run:

```bash
SNIPER_DISABLE_FILE_TELEMETRY=1 ./.venv/bin/python -m tools.research_pipeline \
    --split validate --workers 2 --json
```

No rule, variant, cost, split or gate was modified. A suspend now loses at most the
symbols in flight, because each completed symbol's signal table is already persisted.
Holdout remains untouched and still requires an explicit single-use human decision.

### Results (2026-12-06): completed, 8 symbols, both splits

Runner: `tools/research_pipeline.py --split validate --workers 2` (see the execution note
above). Runtime 2 h 23 m. Universe complete: all eight symbols loaded in both splits, so
Rule 4 is satisfied and the verdict stands.

Validate split, 2026-03..2026-06. A0 is TTF as reproduced today.

| variant | trades | winrate | gross R | cost R | net R | profit factor | boot. lower 99.17% (net) | same sign |
|---|---|---|---|---|---|---|---|---|
| A0 | 1210 | 31.74% | +0.0268 | 0.5591 | -0.5323 | 0.395 | -0.6186 | 8/8 |
| A1 | 1220 | 30.66% | +0.0215 | 0.5727 | -0.5512 | 0.383 | -0.6338 | 8/8 |
| A2 | 1210 | 31.74% | +0.0274 | 0.5593 | -0.5319 | 0.395 | -0.6184 | 8/8 |

Explore net R, same sign as Validate: A0 -0.5027, A1 -0.5219, A2 -0.5031.

**Rule 1, gross edge gate:** A0 gross is +0.0268 R, above zero, so the gate does not fire.
Recorded honestly: the gross edge is positive but of a magnitude indistinguishable from zero
for 1210 trades, and it is about 21 times smaller than the per-trade cost. Stop distance is
therefore not excluded as a lever by the rule as written, but nothing here suggests it can
close a 0.56 R gap.

**Rule 2, paired A2 - A1 (information only):** 1209 paired events, 11 A1-only and 1 A2-only
unmatched. Mean paired difference +0.0187 R with a 97.5% one-sided bootstrap lower bound of
+0.0023 R. The wider hard stop is marginally better and the difference is real but tiny next
to the cost gap.

**Rule 3, promotion:** every variant fails both `net_gt_0` and `lower_99_17_gt_0` (lower
bound around -0.62 R). All three are REJECTED on the Validate split. No variant is eligible
for Holdout, and Holdout was not read.

**Consequence:** no SHADOW change, no leverage change, no stop-distance change. TTF as
reproduced today shows no exploitable edge: for it to be viable its gross expectancy would
need to be roughly 21 times larger, which is a structural problem, not a tuning one. The
negative result is consistent across Explore and Validate and across all eight symbols.
