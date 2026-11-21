# REAL stop and risk hardening
Fix three authorized protective-stop/risk gaps, without activating REAL or changing T6.
Keep each behavior in its own tested and independently verified work-unit commit.

## Specs
- S1: User authorized the recommendation to prioritize the three REAL protection gaps:
  "vamos con eso miestras eperamos a t6" (L1). Validate protective stop trigger levels in
  entry, amendments, wallet recovery and bootstrap reconciliation, not just identity/type/quantity.
  Reject absent/nonfinite/nonpositive or contradictory trigger data as proof of adequate coverage.
  Accept a genuinely more-protective stop, including profitable trailing levels. Use price-tick
  tolerance, not quantity tolerance. Never credit an invalid replacement before cancelling an
  existing stop. Preserve the structural predicate used to retain stops during emergency closing.
- S2: Bound protection for externally adopted REAL positions by the existing combined risk budget,
  rather than a literal +/-5% stop. Cover wallet and bootstrap adoption paths. Do not replace an
  existing stronger protective stop unnecessarily or cancel protection before a replacement is
  verified. An entry-based nominal stop budget does not guarantee realized losses under gaps.
- S3: For exposure that cannot be protected within its entry-based budget, user selected
  "Conservar protección + HALT y resolución manual" (L2): retain verifiable HARD SL protection,
  block new entries and require manual resolution. If protection is not verifiable, preserve the
  existing emergency fail-safe. Do not move a crossed stop outward and label the risk compliant;
  do not introduce automatic partial reduction or a new automatic-flatten policy.
- S4: After overrides and sizing multipliers, veto final REAL nominal risk above the existing
  combined budget min(balance * configured risk percentage, enabled USD ceiling). Invalid
  financial inputs fail closed. Preserve prior PAPER/SHADOW behavior with explicit regressions.
- S5: Implementation and verification are offline/isolated only. Do not activate REAL, read or
  modify .env/.env.example/secrets, send live exchange orders, alter datasets or actual Holdout,
  restart T6, or mix the pending T11 edits into these commits. Preserve exchange authority,
  stable order identities, no non-idempotent retries, and lock order from AGENTS.md.
- S6: Observe reproducible RED before each fix, GREEN and applicable preservation checks, then
  independent verification. Native review follows its user-owned consent and authority. A
  required unavailable check blocks completion; no invented PASS or equivalent retry loop.

- S7: User: "continuemos con el paso util", accepting the prerequisite: "resolver el
  aislamiento de las pruebas: evitar que importen configuración privada y contener
  red/escrituras". Validate an offline runner before resuming T2/T3. Preserve S5; do not retry
  the blocked T1/T11 independent verification as part of this prerequisite.

## Tasks
- T0: S1-S6, route parent + two read-only judges, commit: pending - DONE: both assessments
  reviewed, user fallback policy resolved in L2; narrow implementation boundaries recorded in L6.
  No runtime tests performed at this static planning stage.
- T1: S1/S5/S6, route bounded worker + independent verifier, commit: 17ecb07 - BLOCKED:
  trigger-aware coverage committed; native review approved/acknowledged, functional gates green.
  Independent verification unavailable under isolation constraints; no equivalent retry.
  Recovery is phased: A pure validator with bounded tests, then B caller integration and
  deterministic emergency-retention fixtures. Neither phase alone completes T1.
  Risk: item 2 (execution guards), item 3 (shared protection contracts).
- T2: S2/S3/S5/S6, route bounded worker + independent verifier, commit: pending - BLOCKED:
  read-only map complete; no implementation or RED/GREEN. Worker lacks a background runner
  and cannot safely import runtime configuration with the current test invocation.
  Requires a validated offline isolated runner before implementation can resume.
  Risk: item 2 (execution guards), item 3 (wallet/bootstrap protection contracts).
- T3: S4/S5/S6, route bounded worker + independent verifier, commit: pending - PENDING:
  enforce combined risk budget on final REAL sizing including overrides.
  Risk: item 2 (risk guards), item 3 (shared entry behavior).

- T4: S5/S7, route bounded worker + independent verifier, commit: pending - IN PROGRESS:
  runner implemented; 8 containment tests green, independent S5/S7 PASS, application smoke
  3/3 RC0 under current manifest. QA strict remains RC1 for pre-existing tracked .env.example;
  user authorized this exact baseline exception for local T4 commit/native review, not gate changes.
  Native review and commit pending; private file remains unread/unchanged/unstaged.
  Fail closed on unsupported isolation; documented installed-public-software trust boundary.
  Risk: item 2 (filesystem/network containment), item 5 (test execution environment).

## Log
- L14: User selected "Autorizar excepción acotada para T4" (allow_t4_baseline_exception):
  "Continuar con commit local y revisión nativa solo del runner; conservar explícitamente el
  QA RC1 por ese archivo preexistente. Sin cambiar el gate, publicar ni tocar T11."
  This is a baseline-only delivery disposition, not QA PASS or native review consent.
- L13: QA strict job-3 RC1: staged applied (906 added lines), tracked paths checked;
  only finding reported: .env.example sensitive tracked file. That path is pre-existing,
  outside this unit, and was not read, changed or staged. Gate not weakened or rerun.
  No commit created; five task-owned files staged, T11 excluded. Human disposition required
  for this baseline policy conflict; functional/independent PASS does not turn QA failure green.
- L12: T4 worker mwqk5oy0-2-dx8l observed missing-runner RED then 6-test GREEN. Independent
  initial scope left two gaps: arbitrary untracked Python sources and descendant timeout proof.
  Targeted correction mwqkkpbx-4-4b1m observed 2 RED failures, then 8-test GREEN; source mounts
  now require Git-index eligibility within public package allowlist except two exact task files.
  Synthetic untracked files remain inaccessible/unchanged; pidfd proves detached descendant dies
  on timeout. Independent mwqkvkms-5-vqij: S5/S7 PASS, RC0, 8 tests in11.573s, no skips.
  Parent current-manifest smoke job-2 RC0, 3 PAPER/SHADOW tests. joblib warns readonly filesystem
  and serial fallback; this is NOT parallelism evidence. No T1/T11 proof was rerun.
  Ruff check passed; format --check RC1 (3 files), deterministic formatter applied, final Ruff
  check/format RC0 and 8 tests RC0 in12.009s. Full suite not run: bounded runner acceptance only.
  Four coherent runner/test/doc artifacts; no trading code changed. System/Python installation
  trees are assumed public software; not a boundary for secrets installed inside those trees.
- L11: User: "continuemos con el paso util". Parent selected the accepted runner prerequisite,
  not new trading behavior. Read-only map mwqk0lez-1-2uhu found bwrap available, dotenv import
  side effects, and non-system Python 3.12 venv dependencies requiring explicit public mounts.
  Namespace capability probe via env -i/timeout10s/bwrap unshare user,pid,net,ipc,uts returned
  RC0 with empty stdout/stderr. This proves namespace setup only, NOT runner containment.
  Full canary/network/read-only/scratch/config-import probes and functional smoke still pending.
- T2 worker mwptusz7-l-o3i8 returned blocked with zero edits and no tests. Its tools lack
  bash_background; ordinary configuration imports call load_runtime_env/load_dotenv. Parent
  confirmed these imports in operational.py and portable_paths.py by source inspection only;
  tests/__init__.py disables telemetry but not runtime configuration loading. No isolated runner
  has been validated, so T2 is not implemented or verified. T1/T11 verification was not retried.
- Resume reconciliation: git confirms T1 commit 17ecb07 and only T11 dirty paths. Prior
  independent-verification blocker remains; commit/native approval do not establish that proof.
  Repeated wallet/trade-helper reads were stopped without edits or new tests. T2 read-only map
  mwptr1u8-k-46t4 identifies wallet network calls under adoption lock, bootstrap balance fetched
  after adoption, generated wallet identities masking external stops, and guardian local-SL
  interaction with crossed budget targets. T2 must preserve actual fallback protection level;
  budget compliance and verified protection are distinct. No T6 operations or result claims.
- L1: User: "vamos con eso miestras eperamos a t6". Immediate accepted recommendation:
  prioritize REAL protection gaps (stop trigger, external +/-5% adoption, override percentage
  budget), keep bot out of REAL, separate tested/verified local work units. No publishing.
- L2: User selected "Conservar protección + HALT y resolución manual"
  (verified_protection_halt_manual) for already-open external exposure that cannot meet an
  entry-based risk budget with a placeable stop. Preserve existing emergency fail-safe when no
  protection is verifiable. No actual position operations authorized or performed.
- L3: Starting branch research/edge-20usd, HEAD ff30c78db91d1f14564887f85a26441b75385af5.
  Existing unrelated-to-this-unit dirty paths must remain intact: tools/hypothesis_backtest.py,
  tools/stop_cost_backtest.py, tests/test_hypothesis_backtest.py,
  tests/test_stop_cost_backtest.py, odd/tasks/shadow-telemetry-integrity.md.
  Prior T11 native reviews approved, independent functional proof partial; not closed by this work.
  T6 already launched detached; do not restart or change it.
- L4: JD-A static assessment: trigger checks absent in shared ACK and structural predicates;
  structural predicate also preserves stops during emergency closing, so do not globally tighten
  it and accidentally cancel protection. Use normalized triggerPrice/stopPrice and raw info
  equivalents, never substitute limit order price. Validate references/ticks and accept genuinely
  stronger trailing protection. External adoption also exists in bootstrap; current-market trigger
  reference (MARK_PRICE vs CONTRACT_PRICE) matters. Override final USD guard alone misses balance
  percentage. No runtime tests were performed by the judge.
- L5: Forecast: three coherent code units, approximately 250-400 authored diff lines each if
  existing helper boundaries permit; exact sizes not yet known. ~400 is advisory, never omit
  tests/docs or cosmetically compress. Delivery strategy ask-on-risk; current PR already oversized.
  Any future publication/history split remains separate from authorized local work-unit commits.
- L6: Both independent assessments agree on all three gaps. Parent decisions: trigger proof uses
  normalized/raw triggerPrice and stopPrice, never order.price as a substitute. Keep structural
  retention separate from adequate coverage; no broader quantity-rounding change in T1. T1 wires
  expected bounds/tick tolerance through existing callers and adds explicit REAL vs simulation
  regressions. T2 reuses existing budget semantics across wallet/bootstrap, preserves existing
  bootstrap size limits (no new arbitrary cap), honors L2, and keeps exchange/network calls out
  of bot.lock; that necessary concurrency boundary requires independent verification too.
  No unrelated position-field normalization refactor or IOC fill policy changes in this feature.
  T3 reuses the same budget helper as applicable; similarity search ordering remains unchanged.
  The initial ~400-line target is advisory: caller integration and preservation tests stay with
  the behavior even if its coherent unit exceeds that target. User funds/modes remain untouched.
- L7: Initial T1 worker returned partial after adding 16 tests (+363 lines), no runtime/docs
  implementation. Five-module RED timed out at30s, no final RC/count or assertion details:
  that invocation failed and is not retried or migrated. Manual formatting cycle exhausted its
  worker-local corrections (including a repaired comma error); Ruff still required four files.
  Parent inspected Ruff's exact diff and applied the deterministic formatter once (4 files), not
  another manual guess. Then ran a NEW narrower pure test, not the timed-out suite:
  tests.test_execution_safety.HardSlTriggerValidationTest.test_missing_trigger_never_uses_generic_price
  returned exit1 in0.001s, TypeError unexpected expected_stop_price. This is detailed RED for the
  pure validator API, not GREEN or complete integration proof. Revised hypothesis/scope: first
  implement and test only pure validation (no network/emergency-close loops); then integrate
  callers and repair deterministic mock teardown separately. Budgets remain tied to their prior
  invocations; do not repeat the five-module timeout or reset its outcome.
- L8: PhaseA worker mwpjyyuw-e-absp failed on provider quota with no edits. User: "retoma y
  continua". Parent implemented PhaseA inline in core/execution_safety.py: pure
  hard_sl_trigger_adequate (normalized/raw triggerPrice/stopPrice, never price; invalid,
  missing, contradictory fail closed; directional target with tick slack; stronger trailing
  passes) and optional expected_stop_price/price_tick on hard_sl_ack_looks_valid (omitted keeps
  legacy structural check; explicit None invalid). hard_sl_protective_order unchanged.
  GREEN: 26 pure tests OK in0.006s; Ruff check/format and diff-check OK. Emergency-retention test
  passes alone (1.79s). Timeout diagnosis: per-module runs total ~40s (execution_safety3s,
  guardian4s, reconciliation2s, wallet17s, execute_order14s), so the old single 30s budget was
  exceeded by duration, not a hang. PhaseB RED (callers not wired): guardian amendment3 fails,
  entry abort3 fails, bootstrap discovery/ACK3 fails, wallet discovery/verification4 fails and
  invalid-replacement3 errors. PhaseB runs each module separately under30s.
- L10: Parent finished PhaseB inline and found three existing tests with stale fixtures that only
  had structural ACKs, not trigger-adequate ones: advanced runtime flows (SOL/USDT, sl 99),
  smart-exit guardrail (XPL/USDT, sl 1.01) and recovery drill (BTC/USDT, sl 49950-ish). Updated
  the ACKs and one recovery order to carry the intended trigger, preserving the test intent;
  no assertion weakening. Full suite first pass: 1593 tests, 3 failures, 4 skipped. Fixes above
  made the suite green on the next run (job-9 running); gates contracts/smoke/chaos/recovery
  followed. Existing T11 dirty changes and ODD tracking files remain untouched.
- L9: PhaseB worker mwpk62te-f-qx25 also failed on provider quota with no edits; parent did
  PhaseB inline. Added pure price_tick_for_symbol (PRICE_FILTER tickSize from loaded markets,
  CCXT TICK_SIZE precision fallback, else 0 = strict). Wired expected stop + tick into all four
  REAL ACKs (entry sl_val, guardian new_sl, wallet repair sl_price, bootstrap orphan sl) and into
  wallet _hard_sl_order_covers_trade (target trade["sl"]) and bootstrap _find_existing_orphan_stop.
  Structural predicate unchanged; only execution_service emergency retention uses it alone.
  Existing valid fixtures lacked triggers and failed as expected (guardian 2, entry 10, wallet
  14, bootstrap 3): updated to carry the intended trigger (mocks echo requested stopPrice;
  partial-stop fixture keeps an adequate trigger so it still tests amount rejection). Note: one
  entry rerun first raced with a parallel fixture edit; isolated spy showed ACK 99.0 vs target
  99.0, rerun green. GREEN per module: execution_safety 38, guardian 6, reconciliation 42,
  wallet 31, execute_order 62. Ruff check/format (after formatter), mypy, silent-pass and
  diff-check OK. Technical memory entry added. Full suite/contracts/smoke/chaos/recovery job-8
  running; independent verification and native assess pending before commit.
- L10: Full suite job-9 green: 1593 tests, 333.997s, OK (skipped=4); contracts RC0, smoke RC0,
  chaos RC0 (8 scenarios) and recovery RC0 (within target). T1 candidate remains uncommitted;
  independent verification, native review consent and commit still required.
