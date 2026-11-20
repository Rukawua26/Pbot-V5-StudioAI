# Shadow telemetry integrity
Make SHADOW campaign telemetry trustworthy before any strategy decision: unique trade identity
for close events and recorded filter decisions. Observational only: no trading decision changes.

## Specs
- S1: Every `shadow_trade_closed` event carries `trade_uid`, a stable identity unique per trade
  (not the bare symbol). `tools/shadow_validation_report.py` deduplicates exactly by identical
  `trade_uid` and nothing else. Legacy events without `trade_uid` are never deduplicated; the
  report states how many there are and that duplicates cannot be detected among them (user
  decision L12). Evidence: two distinct XRP/USDT closes (+1.66 and -2.30 USD) in
  `consolidation_baseline_v3` were collapsed because `trade_instance_id` fell back to `trade_key`
  == symbol.
- S2: `filter_decision` SHADOW validation events are actually written. Evidence: 342 `scan_cycle`
  and 6 `shadow_trade_closed` events but zero `filter_decision` events in
  `logs/runtime_metrics.jsonl`, although `core/signals/filters.py:1085` calls
  `emit_filter_decision`. Find the root cause and fix it without changing any filter outcome.
- S4: Offline test of the pre-registered hypotheses in `docs/research/prereg-ema-hypotheses.md`
  (H1, H2, baseline, splits, costs, acceptance criteria exactly as registered), as a read-only
  tool that never touches `core/` or runtime state. Holdout runs only by explicit parent decision.
- S3: Independent verification of S1-S2 (tests, lint, report on real data, no trading behavior
  change).

- S5: Escalated native review: inspect the escalation and take the continuation the provider
  offers; never disable RDD or release authority without an explicit offered route.
- S6: Pre-registered offline experiment on stop distance versus execution cost for the bot's
  own Triple Timeframe signals (docs/research/prereg-stop-cost.md), registered before results.
- S7: Root cause of SHADOW closes far beyond the HARD SL right after a restart (SNDK -2.89 R,
  XAU -1.47 R, both closed 2026-09-25T17:18:53Z in run 468c23fec2ff); fix if it is a defect.

- S8: With a new flag (default off), SHADOW computes guardian PnL exactly like REAL (percent on
  notional, threshold REAL_HARD_SL_PERCENT) so SHADOW exits mirror REAL exits ("si que el shadow
  calcule el hard igual que real ya que el shadow es el que dara los datos para entrenar a real").
  Default-off behaviour stays identical; REAL behaviour never changes; the flag is part of the
  campaign config identity.

- S9: Update docs/roadmap/mejoras-pendientes.md so it reflects the verified current state (this
  feature's findings and decisions) and has no contradictory statuses.
- S10: Fix the flaky test test_audit_symbol_maturity_and_fetch_update_data (transient
  "Directory not empty" while cleaning its temporary directory).

- S11: Speed up the offline backtests by running symbols in parallel; results (trades, metrics,
  bootstrap bounds, verdicts) must be identical to the sequential run.
- S12: Read-only investigation and fix proposal for the REAL stop gaps recorded in L14.
- S13: Prepare push and PR of research/edge-20usd; nothing is published without the user's
  confirmation.

## Tasks
- T1: S1, route worker, commit: none (repo policy: no commit without explicit request) - DONE:
  `trade_uid` emitted (entry_client_order_id or symbol+side+open_time+entry); report dedupes by it,
  legacy fallback kept. 15 tests OK, report 6 closes.
- T2: S2, route worker, commit: none - DONE: root cause = all 8 TTF return paths bypassed the
  emission at filters.py:1085; now one observational wrapper emits once per evaluation
  (filters.py:462), results unchanged. 6 new + 76 existing tests OK.
- T4: S4, route worker, commit: none - DONE: tools/hypothesis_backtest.py + 15 tests; H1 and H2
  rejected in Validate (net -0.49R / -0.39R, pre-cost -0.24R / -0.19R, equal to coin-flip
  baseline); holdout unused.
- T5: S5, route parent, commit: none
- T6: S6, route worker, commit: pending
- T7: S7, route investigation then worker, commit: pending
- T8: S8, route worker + gentle-ai-verify (runtime critical: guardian), commit: pending
- T9: S9, route worker (docs only), commit: pending
- T10: S10, route worker, commit: pending
- T11: S11, route worker, commit: pending
- T12: S12, route explore (read-only), commit: none
- T13: S13, route parent, commit: none
- T3: S3, route gentle-ai-verify, commit: none - DONE: re-verification PASS S1, S2, S4
  (hash-identified candidate, 114 tests, probes, report 6 closes).

## Log
- L1: "quiero que resuelvas todo lo que se necesita tienes mi autorizacion debes corregir o hacer
  las correcciones a fondo ademas quiero saber si esta informacion es de utilidad para mejorar lo
  que tenemos si es necesario modificaremos lo que tenemos me entiendes la idea" (followed by an
  EMA 3/9/20/50/200, "Ley Quero", tercios/fractales, Bollinger, SAR, trailing strategy description).
- L2: Baseline CI gates all green on 878d7c1 before changes.
- L3: Interim report fix (uncommitted) in tools/shadow_validation_report.py: symbol-valued ids are
  not identities; fallback key = campaign, symbol, side, rounded entry/exit/pnl, event minute.
  Native review lineage review-66dca1f0d4d959f0 escalated (targeted validator rejected); residual
  edge cases need a real per-trade id (T1).
- L4: "vamos a ir realizando esto mientras esperamos los otros resultados si lo ves conveniente"
  (approved plan: pre-register hypotheses, held-out split, random baseline, backtest offline,
  only a holdout survivor goes to SHADOW). Hypotheses registered before any result.
- L5: Verify finding on S2: logger failure inside the telemetry except could escape; fixed with
  nested guard + RED/GREEN test. Inline gates after T1/T2: compileall, ruff, mypy, smoke, silent
  pass, contracts, chaos 8/8, recovery drill OK; full suite 1533 OK (4 skipped); report 6 closes,
  -13.90 USD. A first suite run showed 1 error from the T4 test module being written concurrently
  (1519 tests); clean rerun green. Independent verify unavailable: it requires an immutable
  committed candidate and repo policy forbids commits without an explicit request.
- L6: Second verify (hash-identified candidate) found: S2 emergency print could raise
  (BrokenPipeError) -> replaced with logging (handlers never raise); S4 baseline exit gated the
  next hypothesis event -> only the hypothesis book gates. Both RED/GREEN tested; backtest rerun
  (results updated in docs/research/prereg-ema-hypotheses.md); full suite 1534 OK (4 skipped).
- L7: Re-verify PASS S1/S2/S4. Added durable regression with a StreamHandler whose stream raises
  BrokenPipeError (verifier recommendation). Native review: assess unavailable (untracked
  declaration error, also with explicit selection); old lineage review-66dca1f0d4d959f0 escalated.
  Commits pending explicit user authorization (repo AGENTS policy).
- L8: User: "vamos hacer los dos puntos como lo recominedas" + proposal to run the bot with $100.
  Commits 8713056 (S1+S2) and da4600e (S4) on research/edge-20usd; slice boundary: both commits
  are this feature's only slices (branch already carries ~15k lines vs origin/main from earlier
  work). Cost measurement on the 6 consolidation_baseline_v3 closes: fees = 0.40 R on every trade
  (0.2% round-trip on notional vs HARD SL -5% of margin at 10x = 0.5% price distance). Capital size
  does not change this ratio. SNDK closed at -2.89 R and XAU at -1.47 R (stop overshoot; both
  closed at the same second after a restart) - not yet investigated.
- L9: Native review lineage review-bfc59f80c725f997 (committed 878d7c1..HEAD) found 5 critical
  findings (telemetry fallback, mixed identities, slippage counted as gross, subset could pass,
  baseline overlap unlabeled). Bounded correction 4e785dd (158 diff lines of 190 planned),
  116 focused tests OK. Targeted validator rejected it: lineage escalated (native_stop_required).
  Corrected backtest: gross before fees+slippage ~0 R (H1 +0.005, H2 +0.007 in Validate); the
  whole net loss (-0.49 R / -0.39 R) is execution cost. Non-blocking follow-up: trade_uid fallback
  without order id and open_time is not unique (core/shadow_validation.py:202).
- L10: "si eso tres puntos hay que darle la atencion adecuada la que necesiten te autorizo"
- L11: Recovered lineage review-5b76c8c197b3e64f (actor miguel). It found 5 more dedup findings;
  bounded correction 2345499 (176 lines, 19 tests OK, real report unchanged). Targeted validator
  rejected it again: second escalation. Each heuristic for legacy events (no trade_uid) opens new
  edge cases. S7 root cause: SHADOW stops are local checks; after ~17 h downtime the two restored
  trades closed at the first available price beyond the stop (fidelity defect, SHADOW only).
- L12: User decision: "Simplificar: deduplicar solo por trade_uid" (legacy events counted as-is
  with a warning). S1 rewritten accordingly.
- L13: User declined a second native recovery (review-5b76c8c197b3e64f stays escalated). Commits
  2e13155 (uid-only dedup), 8d780e4 (RECOVERY_GAP separation), f3e67c4 (stop/cost tool),
  7b42d8b (no trade_uid without order id or open_time, verifier finding). Independent
  re-verification with own probes on 878d7c1..7b42d8b: PASS S1, S2, S4, S6 (tool), S7; 140 tests,
  lint, contracts, smoke OK; real report 6 closes, -13.9043. Full-data S6 run in progress.
- L14: Read-only investigation (REAL stop vs REAL_HARD_SL_PERCENT). The guardian computes the hard
  SL on MARGIN only for SHADOW/simulated PAPER (core/bot_guardian.py:630-642) and on NOTIONAL in
  REAL (core/trade_helpers.py:421-433). Defaults: REAL -3% of notional ~ 2.8% adverse price;
  SHADOW -5% of margin at 10x = 0.5% price. So SHADOW does not mirror REAL exits: its stop is
  ~5.6x tighter, which explains the 0.40 R fee drag measured on SHADOW closes. REAL exchange stop
  sl_val <= 3% price (core/trade_entry.py:992-1002); sizing uses sl_val, so planned gross risk
  per position <= min(1.2% balance, MAX_RISK_USD $2) (core/risk_engine.py:317-332). Gaps: wallet
  sync/reconciliation never validate the trigger level; manual positions adopted with +-5%
  (core/bot_wallet_sync.py:818-821); overrides can bypass the risk percent
  (core/trade_entry.py:629-632); no guaranteed realized maximum on gaps.
- L15: "vamos hacer como recominedas si que el shadow calcule el hard igual que real ya que el
  shadow es el que dara los datos para entrenar a real me entiendes la idea"
- L16: T8 implemented; full suite 1571 OK (one earlier run had a transient tempdir-cleanup error
  in the unrelated data-service test, green on rerun and 3/3 isolated).
- L17: T8 commit 9c1828a; independent verify PASS (A/B probes base vs candidate: flag off 24
  scenarios identical, SHADOW flag on equals REAL, REAL unchanged, hard SL priority intact,
  fingerprint changes, 83 tests, chaos 8/8, recovery 3/3). The next campaign with the flag on must
  use a new campaign name; it is not comparable with earlier SHADOW windows.
- L18: User chose, while T6 runs: "Actualizar el roadmap con lo aprendido" and "Arreglar el test
  inestable".
- L19: T9 roadmap 16ea8ad; T10 flaky test fixed 8d97b35 (fixture joined executors before tempdir
  removal; deterministic RED/GREEN, 30/30). T6 full-data run lost twice with the session
  (reached explore 5/8 symbols, ~45 min/symbol, single core); relaunched detached with setsid nohup,
  output in reports/stop_cost/ (gitignored), completion marker reports/stop_cost/done.
- L20: User chose: "Acelerar los backtests (paralelizar por simbolo)", "Investigar los huecos del
  stop en REAL", "Preparar push y PR de la rama".
- L21: T12 read-only findings (REAL stop gaps), ranked: (a) CRITICAL - the shared protective-stop
  validator (core/execution_safety.py:19-79,102-130) never checks the trigger level; wallet sync
  (core/bot_wallet_sync.py:49-79,249-258), bootstrap reconciliation (core/reconciliation.py:509-530),
  entry (core/trade_entry.py:1214) and guardian amendments (core/bot_guardian.py:79) accept a stop
  at any level; tests use fixtures without trigger. No monetary ceiling. (b) HIGH - wallet sync
  adopts external positions with a literal +-5% stop and no size bound
  (core/bot_wallet_sync.py:818-821,831-875), reachable every 15 s in REAL; $1000 notional -> $50.
  (c) LOW - sizing override (core/trade_entry.py:629-632) still bounded by the final $2 veto but
  can exceed the 1.2% budget. Fixes not implemented: REAL runtime critical, needs user decision.
