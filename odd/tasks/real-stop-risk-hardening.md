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
- S8: User: "vamos hacer lo del bot lo demas lo dejamos por fuera por ahora" (L15), then
  selected "T2 + T3 + R8: tope de riesgo en REAL (recomendado)". R8 (min-notional can force a
  REAL position whose risk exceeds the per-trade risk percentage; origin
  `odd/tasks/runtime-safety-full.md`) joins this feature as the minimum-order side of S4. When the
  exchange minimum notional would force a REAL position whose nominal risk exceeds the same
  combined budget as S4, min(balance * configured risk percentage, enabled USD ceiling), the entry
  must be vetoed (fail closed); never size up past the budget. Invalid financial inputs also fail
  closed. Preserve PAPER/SHADOW behavior (including their min-notional sizing) with explicit
  regressions. S5/S6 apply unchanged.

- S9: User selected "Corregir T2 fuera de esta revisión (recomendado)" (L26): fix the seven
  corroborated native-review findings on T2 in small, separately reviewed commits, outside the
  open native lineage. S2/S3/S5/S6 apply unchanged. The open lineage is not approved by this
  work and publishing stays blocked until it is resolved.

## Tasks
- T0: S1-S6, route parent + two read-only judges, commit: pending - DONE: both assessments
  reviewed, user fallback policy resolved in L2; narrow implementation boundaries recorded in L6.
  No runtime tests performed at this static planning stage.
- T1: S1/S5/S6, route bounded worker + independent verifier, commit: 17ecb07 - CLOSED (L38):
  trigger-aware coverage committed; native review approved/acknowledged, functional gates green.
  Independent verification, previously unavailable under isolation constraints, is now DONE in its
  two required phases: (A) a pure 39-row trigger matrix and a 21-row structural matrix with exact
  verdicts, (B) caller parity (15 rows) plus deterministic retention and repair fixtures. No core
  defect was exposed; the tests are preservation tests, so there is no RED and none was faked.
  Recovery is phased: A pure validator with bounded tests, then B caller integration and
  deterministic emergency-retention fixtures. Neither phase alone completes T1.
  Risk: item 2 (execution guards), item 3 (shared protection contracts).
- T2: S2/S3/S5/S6, route bounded worker + independent verifier, commit: pending - DONE
  (implementation + local green + verifier defects corrected; independent verification
  re-run and commit pending): the runner prerequisite is satisfied by commit 4ac9a24 (T4).
  Implemented in L19: both adoption paths bound their protective stop with
  `combined_risk_budget_usd`, retain stronger verified stops, replace weaker ones
  create-validate-cancel, and keep protection + HALT (`ADOPTION_RISK_BUDGET_EXCEEDED`) when
  the exposure cannot fit the budget. Preservation suites green, including
  tests.test_reconciliation after the parent-approved fixture update recorded in L20.
  History of the former block: worker lacked a background runner and could not
  safely import runtime configuration with the then-current test invocation; resolved via the
  validated offline isolated runner.
  Independent verification then found three blocking defects (L22): the wallet path cancelled
  a more protective external stop because retention used order identity instead of the trigger
  level; section D acted on a stale captured trade after leaving `bot.lock`; and a mypy error
  regressed the CI gate. All three are fixed with RED-first tests, and coverage gaps 4-8 are
  closed by durable tests. Local gates green (168 focused tests, mypy RC0, ruff RC0,
  check_no_silent_pass OK); independent verification of this correction is still pending.
  Second independent verification confirmed two of the three defects closed and found the B2
  guard one-shot: section D re-validated once, then `_classify_adopted_stops` (exchange read)
  and `_ensure_hard_sl_attached`/`place_hard_sl` ran network work, so a `close_trade` during
  that read still produced `[('place', 99.5), ('cancel','sl-weak')]` and 3 saves with the row
  deleted. It also found one new test non-isolating: reverting the multi-stop cancel to `[:1]`
  left it green. Both are now corrected in L23 (guard at every boundary + 3-stop test).
  Fourth independent verification closed the L23 concerns and left exactly one residual
  (L24): the CPU-only gap between the post-place `_adoption_boundary_open` check and its
  `bot.db_lock` save still re-wrote a trade closed in that gap as OPEN while
  `active_trades` no longer held it (same class: resurrected OPEN row + orphan
  reduce-only stop). Corrected in L24: that save alone now re-checks identity/OPEN and
  writes inside ONE `bot.lock` acquisition with `bot.db_lock` nested (ascending order,
  no network in either lock), and the verifier's durable
  `tests/test_adoption_guard_boundaries.py` landed with its 5 tests, 7 boundary names and
  expected call sequences unchanged (parent decision: the gates win over the verifier's
  literal whitespace, so only formatting/lint shape was normalized). Focused suites, mypy,
  `ruff check`, `ruff format --check` and `check_no_silent_pass.py` are all green.
  Independent verification of this correction is still pending.
  Risk: item 2 (execution guards), item 3 (wallet/bootstrap protection contracts).
- T3: S4/S8/S5/S6, route bounded worker + independent verifier, commit: pending - IN PROGRESS:
  enforce combined risk budget on final REAL sizing including overrides. Now also covers S8 (R8,
  merged in L17): the min-notional path must veto instead of sizing past the budget, since both
  enforce the same final-budget veto at entry; PAPER/SHADOW regressions required.
  Post-approval advisories from native review are now closed (L25): a non-finite/non-positive
  `final_risk_usd` fails closed as invalid input before it can skip the budget comparison, and the
  REAL stop distance is directional (BUY stop below entry, SELL stop above), so a contradictory
  stop is invalid input instead of a positive distance.
  Implemented (L18): RED 13 failures + 5 errors of 14 new tests, GREEN 14/14 RC0; shared suites
  green. The stale fixture in tests.test_advanced_runtime_flows (partial-fill test) was fixed with
  parent approval: RISK_PER_TRADE_PCT pinned 0.012, sizing 10 -> 5 units ($5 risk vs $6 budget),
  filled 4 -> 2, remaining 6 -> 3 (40% fill ratio kept); 11 tests RC0. Independent verification
  and commit pending.
  Risk: item 2 (risk guards), item 3 (shared entry behavior).

- T4: S5/S7, route bounded worker + independent verifier, commit: 4ac9a24 - DONE (runner
  committed as 4ac9a24 "test(isolation): confine offline checks to public sources and scratch";
  later fix 2fb7dad tolerates unstaged deletions; the .env.example QA baseline exception of L14
  stays as recorded history). Prior status text follows as history - IN PROGRESS:
  runner implemented; 8 containment tests green, independent S5/S7 PASS, application smoke
  3/3 RC0 under current manifest. QA strict remains RC1 for pre-existing tracked .env.example;
  user authorized this exact baseline exception for local T4 commit/native review, not gate changes.
  Native review and commit pending; private file remains unread/unchanged/unstaged.
  Fail closed on unsupported isolation; documented installed-public-software trust boundary.
  Risk: item 2 (filesystem/network containment), item 5 (test execution environment).
- T6: S2/S3/S6 follow-ups from the T5c native review (`review-bbad76bb8fae6328`, approved,
  advisories only; separate later work, never a reason to re-run T5c): require a non-empty
  `fetched_id` before cancelling an orphan (`R2-001`); prefer the provable recorded coid over the
  pending reservation at the existing-stop skip site (`R1-orphan-coid-precedence`,
  `R3-existing-site-coid-precedence`); treat an already-terminal verified orphan as resolved
  instead of halting (`R3-orphan-terminal-status-halt`, `R4-001`); skip only the occupied record
  instead of aborting bootstrap reconciliation, or halt visibly (`R1-bootstrap-conflict-skip`,
  `R2-002`); reconcile the guarded owned-stop persist skip site too (`R4-002`); pin the
  own-coid provenance invariant with a test (`R1-own-coid-invariant`); align the wallet trigger
  reference with the exchange trigger price (`R1-markprice-not-exchange-trigger-reference`).
  Commit: pending - IMPLEMENTED (L30): all seven advisories closed with RED first in one unit
  (core/bot_wallet_sync.py, core/reconciliation.py; 9 new tests). Focused suites 163 RC0; full CI
  block green: 1855 tests OK (skipped=5), coverage 82%, compileall/ruff/mypy/no-silent-pass/
  contracts/chaos 8-of-8/recovery-drill RC0. Independent verification and commit pending.
  Risk: item 2.

- T7: S2/S3/S6 non-blocking advisories from native review `review-a69ce321a0cef457` of `78907d3`
  (approved on all four lenses; advisories only, separate later work, never a reason to re-run that
  review): `R1-bootstrap-conflict-overbudget-halt-skip` (baseline: the conflict branch returns before
  the over-budget halt, so a retained over-budget stop on a contended key never halts, and the
  conflict record carries no over-budget marker); `R2-001` (the helper name and docstring promise
  more than `_provable_orphan_client_id` delivers: the exchange-id match lives at the caller);
  `R3-001`/`R4-liveprice-key-coverage` (the live ticker lookup tries only `<SYMBOL>` and its
  slash-stripped form, so a settlement-suffixed symbol would silently degrade to the mark price,
  with no diagnostic); `R3-002` (`float(... or 15.0)` turns an explicit 0 freshness window back
  into the default); `R3-003` (this document's L30 per-file test count was off by one, corrected in
  place); `R4-stamp-clock-assumption` (`monotonic_now() - stamp` reads as fresh if the writer ever
  stamps with a wall clock; a negative age should be untrusted).
  Commit: pending - IMPLEMENTED (L32): the six substantive advisories closed with RED first in one
  unit (4 RED failures before the fix; the docstring one has no observable behavior to reverse).
  Risk: item 2.

- T8: non-blocking advisories from native review `review-0a3bb3afcc81b98a` of `f528816` (approved on
  all four lenses; separate later work, never a reason to re-run that review):
  `R1-crossmarket-ticker-fallback` (the suffix-stripped key forms let a settlement-suffixed perp
  consume a spot ticker key when the suffixed keys are absent or stale; bounded by exact keys first,
  freshness and the mark fallback, but the instrument mismatch is new);
  `R1-degradation-log-race`/`R3-log-repeat`/`R4-001` (the degradation line is unthrottled and gates
  on the map after the lock is released, so a hot loop can emit it per call during an outage);
  `R2-001` (a zero freshness window still accepts `age == 0.0`, so the documented "nothing is fresh"
  is not enforced at the boundary); `R2-002` (the conflict path duplicates the non-conflict halt
  call, inviting drift); `R2-003` (the 15.0 default is repeated in the fallback and the handler);
  `R3-conflict-skip-coverage` (the false branch of the conflict halt relies on pre-existing tests
  rather than an explicit new assertion).
  Commit: pending - IMPLEMENTED (L34): all eight closed with RED first (4 observed failures; the
  shared-constant and helper-extraction items have no observable behavior to reverse).
  Risk: item 2.

- T9: non-blocking advisories from native review `review-52280e87d788e9fd` of `9c99183` (approved on
  all four lenses; separate later work, never a reason to re-run that review):
  `R3-001`/`R4-001` (the cross-instrument notice added in this unit is emitted on EVERY successful
  call, not latched like the degradation line — it reintroduces exactly the per-call repeat the same
  unit removed elsewhere); `R1-latch-clear-relog`/`R3-002`/`R4-002`/`R2-001` (reaching the
  1000-symbol bound clears the whole latch set, so every still-degraded symbol re-emits one line and
  the documented exactly-once contract becomes misleading: evict one entry, or record the mass
  re-arm as its own transition event); `R1-crossmarket-reference-still-used` (the settlement-stripped
  spot key is still ACCEPTED as a perp trigger reference, only made visible — a pre-existing
  exposure now surfaced, so the decision to accept or reject it is still open).
  Commit: pending - IMPLEMENTED (L36): cross-instrument references REJECTED (same-instrument keys only,
  the position mark is the right fallback), cross-instrument notice deleted, latch evicts one entry.
  Risk: item 2.

- T10: advisories from native review `review-de0d978f3739ff81` of `ad05ab6` (approved on all four
  lenses). `R2-001` is CLOSED in `57de77d` (the rejection test now requires exactly one emitted line
  and that line to be the degradation notice, so no cross-instrument warning in any wording can
  pass). The rest are ACCEPTED AS KNOWN STATE, deliberately not scheduled: `R2-002`/`R3-002`/
  `R4-latch-evict-relog-churn` (the docstring states one eviction cycle while sustained churn can
  chain evictions; the bound holds and base `clear()` re-logged every symbol at once, so this is
  strictly better than baseline); `R3-001` (the `pop()` on the bound relies on `_TICKER_DEGRADED_
  SYMBOLS_MAX >= 1`, true by the constant and pinned by a test, but without an inline guard);
  `R3-003` (the same-instrument keying of `live_prices` is inferred from the writer and the prior
  comment, not proven by this candidate).
  Decision: the review chain T6 -> T7 -> T8 -> T9 produced only non-blocking findings of decreasing
  severity (protection warnings first, then log churn and documentation precision), and two of the
  T8 findings were regressions of the unit's own fix rather than of shipped behaviour. Further
  advisories are recorded here as accepted known state instead of opening a new task, so the unit
  of work stays the protective behaviour, not the log text.
  Risk: none scheduled.

- T5: S2/S3/S5/S6/S9, route bounded worker per unit (sequential: T5a and T5c share
  `core/bot_wallet_sync.py`) + independent verifier + native review per commit, commit: pending -
  OPEN. Close the seven corroborated findings of native review `review-1fe29cf2ee213de2` on
  `70b1591` (L26), each with RED first:
  - T5a (IMPLEMENTED, L27; local gates green, independent verification + native review + commit
    pending): retained-stop and repair-reservation writes are atomic with the live-record check
    (`R1-retained-stop-save-race`, `R3-retained-save-race`): identity/OPEN check, mutation and save
    inside one `bot.lock` with `bot.db_lock` nested, status checked before overwrite, no network
    inside either lock.
  - T5b (IMPLEMENTED, L28; local gates green, independent verification + native review + commit
    pending; diff ~690 lines vs the 400 target, accepted): the budget planner never yields a nonpositive, crossed or off-grid target, and does not
    HALT a position whose actual retained stop is within budget (`R3-negative-wallet-stop`,
    `R3-crossed-budget-stop`, `R3-false-over-budget-halt`). A crossed budget target keeps verified
    protection + HALT (S3); never moves a stop outward and calls it compliant.
  - T5c (IMPLEMENTED, L29; local gates green, independent verification + native review + commit
    pending): `protection_verified` comes from a successful full-coverage verification, not from the
    presence of a stop id (`R3-false-protection-report`); a stop the exchange accepted after the
    adoption window closed is reconciled by its exact returned identity, else HALT for manual
    resolution - never cancel arbitrary stops, never retry placement (`R3-orphan-inflight-stop`).
    Also from the T5a native review (`review-fe06661af90ed7fb`, approved, advisories only): the
    repair replacement left in the book when the existing-stop write is skipped after a close
    (`R1-001`, same orphan class); pin `require_open` at the reservation and existing-stop sites
    with moved-status tests in both directions (`R3-require-open-sites-unpinned`); name the
    observed skip cause in the `_persist_live_trade` log (`R2-001`, `R3-skip-log-conflates-causes`);
    move `sl_exchange_order_id = owned_stop_id` in `_adopt_trade_protection` into the guarded
    mutate path (T5a verifier advisory).
  T5a commit: 4af2330 - DONE: independent verifier PASS, suite 1815 OK, chaos 8/8, contracts and
  recovery RC0, native review `review-fe06661af90ed7fb` approved and acknowledged.
  T5b commit: 4bbd2dc - DONE: two independent verifications (the second found and closed one
  defect: bootstrap kept `sl` at the target instead of the retained trigger), suite 1835 OK,
  chaos 8/8, contracts and recovery RC0. Native review of the workspace candidate
  `review-cb2a2274615470e5` never produced a verdict: the reliability reviewer exhausted its
  128000-token output on reasoning (stopReason length, no candidate issue inferred); the user
  chose to commit and review per slice, so the commit was reviewed with risk + resilience only in
  `review-e2650f8f8f179d5f` (approved and acknowledged). The reliability lens remains a
  declared gap for this candidate: reroute that reviewer or split future candidates smaller.
  T5c additions from that review: an ambiguous placement exception in bootstrap must not be
  treated as a plain rejection (`R4-ambiguous-placement-exception-degrades-open`); propagate the
  per-trade over-budget marker to the saved record (`R4-retained-halt-flag-not-propagated`);
  reuse the atomic save in `_retain_existing_stop` (`R4-bootstrap-retain-two-phase-write`); pin
  `sl` to the retained trigger in the classification-retained branch
  (`R4-retained-within-budget-sl-target-asymmetry`); align the wallet trigger reference with the
  exchange trigger price (`R1-markprice-not-exchange-trigger-reference`).
  Risk: item 2 (REAL protection guards), item 4 (adoption/close races).

## Log
- L29: T5c (S2/S3/S5/S6/S9) closed the last T5 unit: the T2 review findings still open plus the
  T5b-review R4s and the T5a advisories. Per finding:
  A) `R3-false-protection-report` (wallet report site): `protection_verified` was
  `bool(trade["sl_exchange_order_id"])`. With a 100-unit position, a one-unit existing stop and a
  failed replacement the trade stayed `HARD_SL_UNPROTECTED` while the over-budget event said
  protection verified: presence of an id is not verification, the failed replacement leaves the id
  pointing at the partial stop. Fix: verified protection = plan available AND (a retained stop whose
  readable trigger covers the whole position, re-checked via
  `most_protective_verified_stop([retained], side, amount)`, or a placement outcome the flow itself
  validated: `_ensure_hard_sl_attached` now reports `coverage_verified` on the ACK-validated
  placement and on the verified existing-stop branch through the always-dict `fallback` context).
  RED `True is not false` (`test_over_budget_failed_replacement_reports_unverified_protection`);
  GREEN with the fix (24 wallet tests OK).
  B) `R3-orphan-inflight-stop` + `R1-001` (same orphan class): a close completing while the
  replacement was in flight cancels only the orders it knows, so a stop the exchange accepted
  afterwards survived live with no owner (post-place window fail, post-place save skip, and the
  existing-stop persist skip). Fix: `_reconcile_orphan_stop_after_close` at the three skip sites:
  exchange exposure first; flat -> identify the EXACT order by the clientOrderId this bot sent
  (`fetch_order_by_client_id`, id+coid match, live status) and cancel only that order
  (`ORPHAN_INFLIGHT_STOP_CANCELLED`); exposure open/unknown, identity unverifiable, lookup or
  cancel failure -> HALT + WALLET_SYNC_HALT snapshot (`ORPHAN_INFLIGHT_STOP_*`) for manual
  reconciliation. Never cancels arbitrary stops, never retries placement, no network inside locks.
  RED 3 failures (no cancel `[('cancel','sl-new')]`, no halt `False is not true`, no identity lookup
  `0 != 1`); a targeted revert of only the existing-stop site re-failed its 2 pinning tests
  (`False is not true`), file restored md5-identical; GREEN 3 new tests + updated close-at-boundary
  expectations (the fixture close leaves the exchange position open, which is exactly the ambiguous
  fail-closed case).
  C) `R4-ambiguous-placement-exception-degrades-open` (bootstrap except branch, T5b-introduced):
  ANY exception from placement - including a network timeout whose outcome is unknown - was treated
  as a rejected replacement when a fallback stop existed, degrading to a retained-fallback OPEN
  record. Fix: an exception always fails closed (fail-safe `ADOPTED_UNPROTECTED` + integrity HALT +
  `ORPHAN_HARD_SL_ATTACH_EXCEPTION` snapshot, now carrying the `sl_client_order_id` for manual
  reconciliation); only an invalid ACK keeps the fallback. RED `'OPEN' != 'ADOPTED_UNPROTECTED'`;
  GREEN; the explicit-rejection fallback behavior is unchanged (existing tests green).
  D) `R4-retained-halt-flag-not-propagated` (both paths): the per-trade marker
  `adoption_risk_budget_exceeded` was set only from the plan verdict, so a retained/fallback stop
  judged over budget on its own trigger HALTed without the saved record carrying the marker. Fix:
  bootstrap `_retain_existing_stop` sets it before its save when `stop_over`; wallet
  `_record_retained` and `_record_fallback` set it inside the atomic mutate (the adoption caller
  passes `_judge(verified)` as `fallback["over_budget"]`). RED `None is not true` on both paths;
  GREEN.
  E) `R4-bootstrap-retain-two-phase-write`: `_retain_existing_stop` wrote `active_trades` under
  `bot.lock` and saved under a separate `bot.db_lock`. Fix: T5a discipline - check before write
  (never overwrite a different concurrent record), record and save inside ONE `bot.lock` with
  `bot.db_lock` nested. RED save-time probe `[(True, False)] != [(True, True)]`; GREEN.
  F) `R4-retained-within-budget-sl-target-asymmetry`: the wallet classify-retained branch kept the
  planned budget target as `sl` while the other two retention sites recorded the real trigger. Fix:
  `_record_retained` pins `sl` to the retained trigger whenever readable, within budget too. RED
  against HEAD core `99.5 != 99.55` (in-place swap with md5-verified restore); GREEN.
  G) T5a review advisories: `R1-owned-stop-id-mutation-outside-guard` -
  `trade["sl_exchange_order_id"] = owned_stop_id` moved into
  `_persist_live_trade(require_open=True)` right after classification (a closed/moved record is
  never mutated and the adoption stops; RED `'weak' is not None`);
  `R3-require-open-sites-unpinned` - moved-status tests in both directions at the reservation and
  existing-stop sites (`test_reservation_and_existing_stop_never_overwrite_a_moved_status`);
  `R2-001`/`R3-skip-log-conflates-causes` - `_persist_live_trade` names the observed skip cause
  (record deleted/replaced vs status moved, with the status value) instead of always saying the
  trade was closed (RED on the message assertions).
  Expected sequences in `tests/test_adoption_guard_boundaries.py` gained the owned-stop save and the
  fail-closed HALT at the two reconcile skip sites: every updated expectation documents intended
  T5c behavior; no test was weakened. PAPER/SHADOW untouched (`test_paper_mode_adopts_nothing`,
  `test_shadow_trade_is_not_adopted` green); client ids unchanged; no non-idempotent retries; no
  network inside locks (`test_live_writes_share_one_ascending_lock_pair_without_network` now pins
  the 4 repair-flow saves). Checks: 5 suites 153 tests RC0 re-run after formatting
  (adoption_risk_budget 52, adoption_guard_boundaries 15, reconciliation 42, wallet_sync_sl_recovery
  31, shadow_wallet_runtime 13); `ruff check core/ tests/` RC0; `ruff format --check core/ tests/`
  RC0 (304 files, the 4 touched files formatted); `MYPYPATH=. mypy --explicit-package-bases core/`
  RC0 (139); `tools/check_no_silent_pass.py` OK; `tools/recovery_drill.py` 4/4 RC0. Rules added to
  `docs/engineering/memoria-tecnica.md`. Out of scope kept out: R1-markprice reference alignment,
  adapter rounding warning. Diff ~670 lines (core 252, tests 415) vs the 400 target: no test was
  weakened; the parent decides acceptance. Full suite, independent verification, native review and
  commit remain parent-owned.
  T5c independent verification closed A, C, D, E, F and G but blocked B at site 1: the reconcile
  call passed `_order_client_id(existing_sl) or pending_coid`, i.e. the clientOrderId read FROM the
  exchange order, making the identity check self-referential; reproduced cancel of a user manual
  stop `sl-user` (coid `user-coid-1`) after a close. Fix: site 1 passes only a coid this bot can
  prove it sent - the pending repair coid, or the trade-recorded coid when the booked order id
  matches the recorded one; otherwise none, and the helper fails closed with
  ORPHAN_INFLIGHT_STOP_IDENTITY_UNVERIFIED. Test
  `test_orphan_reconcile_never_cancels_without_a_coid_the_bot_sent`. Open advisory from the same
  verification: the atomic write landed only in `_retain_existing_stop`; the ACK-valid, failsafe
  and exception writes still use two phases (pre-existing, same class as L24).
- L28: T5b (S2/S3/S5/S6/S9) budget planner hardened (`R3-negative-wallet-stop`,
  `R3-crossed-budget-stop`, `R3-false-over-budget-halt`). Root cause (`core/reconciliation.py`
  `plan_adoption_stop`): the target was `entry -/+ budget/amount` with no bounds: nonpositive for
  small positions (wallet then silently fell back to the repair path's 0.5% default; a negative
  stop was persisted), never compared with the market, so a crossed target superseded a valid
  full-size stop with a placement that cannot succeed; and `over_budget` meant only
  `budget_distance < tick` (entry-based), so a profitable retained stop (100.1 at market 101) or an
  on-grid stop at the budget (100.00 for entry 100.005) HALTed. Fix: `plan_adoption_stop` gains
  `reference_price`; target = budget level (nonpositive long bound to the pre-T2 95%) snapped to the
  tick grid toward the protective side, always positive; with a reference, `crossed` (target at or
  beyond the market) => `over_budget`, `achievable_stop` = tightest grid trigger the market allows;
  without it `crossed=None` (never assumed False) and the legacy one-tick loss-side floor stays.
  `classify_adoption_stops(plan=...)`: a KNOWN-crossed target retains the most protective verified
  full-coverage stop (readable trigger, covers the position) instead of replacing; nothing is moved
  outward, cancelled or reduced. New `adoption_over_budget` judges a retained stop on its own
  trigger with directional loss (profitable => within budget); a stop with unreadable trigger cannot
  claim compliance. Retained over-budget records its real trigger as `trade["sl"]`; the event
  carries the retained trigger, `crossed` and `reference_price`. Reference price: wallet = `markPrice`
  already in the `fetch_positions` payload (no extra call, nothing fetched under a lock); bootstrap =
  the ticker it already fetches (`last`, the STOP_MARKET trigger reference) with the position
  `markPrice` as fallback. Client ids unchanged; PAPER/SHADOW untouched (adoption paths exit early).
  Deliberate limit: with NO reference price the planner does not HALT or retain a weaker stop
  preemptively; the create-validate-cancel path is unchanged (the exchange rejecting a crossed stop
  keeps the old stop and the existing fail-safe/HALT; its acceptance proves placeability). Retaining
  on unknown would break `tests.test_adoption_guard_boundaries` (outside the edit surface, fixtures
  have no `markPrice`).
  RED (`tests.test_adoption_risk_budget`, core restored from HEAD, RC1, 41 run, 19 failures + 14
  errors): `reference_price` TypeError on the 4 plan tests (3 cases + 6 unknown-reference subcases);
  wallet and bootstrap `crossed ... keeps_verified_existing_stop` (`[('place', 99.5), ('cancel',
  'sl-ext')] != []`, long; `[('place', 100.5), ...]`, short), `crossed ... keeps_failsafe` (`0 != 1`
  budget events), `profitable_retained` (`True is not false`, HALT on 100.1 / 99.9),
  `on_grid_stop` (`[('place', 99.995)] != [('place', 100.0)]`, existing stop HALTed),
  wallet `nonpositive` (`0.0 not greater than 0.0`). Bootstrap nonpositive is not RED: its legacy
  preferred stop (98) masks the planner; the unit tests cover the planner for both paths.
  GREEN: 5 suites 137 tests RC0 (guard_boundaries/reconciliation/wallet_sync_sl_recovery/
  shadow_wallet_runtime unchanged and green). Two pre-existing over-budget tests changed their
  existing stop 99.95 -> 99.9 (99.95 costs exactly the $5 budget, so it is no longer over budget).
  Checks: ruff check RC0; ruff format --check RC0 (304); mypy RC0 (139); check_no_silent_pass OK.
  Rule added to `docs/engineering/memoria-tecnica.md`. Not touched (T5c): adapter rounding warning,
  `protection_verified`, in-flight orphans, T5a advisories. Diff ~550 lines (core 316, tests 231)
  vs the 400 target: no test was weakened; the parent decides acceptance.
  L28 addendum (parent decisions after independent verification: size overrun accepted; S3 gap of
  `R3-crossed-budget-stop` closed). Extra root cause (pre-existing, identical on HEAD): a rejected
  or unverified replacement discarded a verified existing stop. Wallet: with a full-size 98.5 stop
  in the book and `place_hard_sl` -> None + `-2021`, `_ensure_hard_sl_attached` called
  `_emergency_market_close_unprotected` (automatic flatten of a protected position). Bootstrap
  (ticker down, no markPrice): `ADOPTED_UNPROTECTED`, `sl_exchange_order_id=None`, the 98.5 stop
  left in the book unrecorded. The same rejection also happens WITH a reference (advisory B: the
  wallet reference is markPrice, STOP_MARKET triggers on last price). Fix, one rule on both paths:
  when the replacement is rejected, its ACK invalid, or (bootstrap) placing raises, and
  `most_protective_verified_stop(superseded)` (readable trigger, covers the whole position, plan
  known) exists, that stop is recorded as the protection (id, client id, its real trigger as `sl`,
  status OPEN) and the adoption HALTs with `ADOPTION_RISK_BUDGET_EXCEEDED` (`retained_trigger`
  = its trigger, `protection_verified` true); no emergency close, no cancel. Wallet:
  `_ensure_hard_sl_attached(fallback={"stop": order})` records it through `_persist_live_trade`
  (identity/OPEN check, mutation and save in one `bot.lock` + nested `db_lock`) and sets
  `fallback["retained"]`; `_adopt_trade_protection` then judges over budget on that stop. Without a
  verified stop (none, partial size, unreadable trigger, or no plan) today's fail-safe is
  unchanged. Not done: preferring retention over a replacement attempt when `crossed is None`
  (the rejection rule already covers it and keeps replacement flows exercised; the guard-boundary
  fixtures needed no edit). Advisory C: the event gains `nominal_risk_basis`
  (`retained_stop` | `planned_target`) so a figure for an unplaceable target is not read as the
  retained stop's risk. Two existing tests changed expectations to the new rule (same intent, "an
  invalid replacement is never credited"): `test_invalid_replacement_keeps_superseded_protection`
  (wallet and bootstrap: stale full-size stop kept as protection + HALT instead of unprotected) and
  `tests.test_reconciliation...test_bootstrap_discovery_and_new_ack_require_adequate_trigger`
  (weaker readable full-size stops 90/110 kept; the unreadable-trigger case still ends
  `ADOPTED_UNPROTECTED`).
  RED (tests.test_adoption_risk_budget on the tree before this fix, RC1, 45 run, 4 failures + 4
  errors, all `test_rejected_replacement_never_discards_verified_existing_stop` subcases:
  wallet `Expected '_emergency_market_close_unprotected' to not have been called. Called 1
  times.` for long/short x no-reference/mark-not-crossed; bootstrap `KeyError:
  'sl_exchange_order_id'` for the same four); the no-verified-stop fail-safe regression
  (`..._without_verified_stop_keeps_failsafe`, no stop + partial stop, both paths) passed on the
  old tree by design. GREEN: 5 suites 141 tests RC0 (guard_boundaries, wallet_sync_sl_recovery and
  shadow_wallet_runtime unedited). Checks: ruff check RC0; ruff format --check RC0 (304); mypy RC0
  (139); check_no_silent_pass OK. Diff now ~690 lines of code+tests (accepted).
  Parent follow-up after the second independent verification (delta PASS, one low-severity
  defect): bootstrap `_retain_existing_stop` set `sl` to the real trigger only when over budget,
  so a weaker but within-budget stop kept after a rejected replacement stayed with `sl=98` vs a
  stop at 96 and the next wallet cycle re-placed, got -2021 and flattened. Fix: `sl` is always the
  real retained trigger (same as the wallet fallback). RED `98.0 != 96.0`
  (`test_rejected_replacement_within_budget_records_real_trigger_as_sl`); GREEN 142 focused tests.
  Full suite then failed only `tests.test_recovery_drill` (CI gate `tools/recovery_drill.py` RC1):
  its "orphan adopted after HARD SL" fixture was a crossed case (long 0.1 @ 50000, last 49950,
  budget $2 -> stop 49980 above market, a real exchange rejects it with -2021). The old drill
  encoded the native defect. Fixture now puts the market at the entry (assertions unchanged)
  and a new scenario `restart_orphan_crossed_budget_stop_halts` pins the crossed HALT. RED
  (KeyError + old scenario failing), GREEN 3/3, drill RC0.
- L27: T5a (S2/S3/S5/S6/S9) retained-stop / repair-reservation / existing-stop saves made
  atomic with the live-record check. Root cause (`core/bot_wallet_sync.py`):
  `_adopt_retained_hard_sl` set sl ids and `status="OPEN"` BEFORE its guard (so a status moved by a
  close was overwritten and then passed the OPEN check) and saved under `bot.db_lock` alone; the
  pending repair client-id reservation and the existing-stop branch of `_ensure_hard_sl_attached`
  also mutated and saved under `db_lock` alone, after the stale-stop cancel. A `close_trade`
  completing between guard and save re-wrote the deleted row as OPEN (L24 class). Fix: new
  `_persist_live_trade(bot, key, symbol, trade, mutate, what, require_open)` mirrors
  `_save_post_place_sl_if_window_open`: identity/OPEN check (`_adoption_window_open`), mutation
  and save in ONE `bot.lock` with `bot.db_lock` nested, mutation only after the check, no network
  in either lock. Retained: `require_open=True`; reservation and existing-stop:
  `require_open=guard is not None` (section A keeps persisting from `HARD_SL_UNPROTECTED`); a
  skipped reservation/adoption returns False (no placement). The existing-stop branch now
  persists BEFORE `_cancel_stale_sl` (replacement is already in the book; the stale cancel only
  runs for a live trade). Client ids unchanged (`_repair_sl_client_order_id`, same seed/count).
  RED (core restored from HEAD, `tests.test_adoption_guard_boundaries`, RC1, 7 failures of 10, the
  5 old tests pass): close after guard left `[save, delete, save]` (retained, reservation) and
  `[save, save, delete, cancel weak, save]` (existing stop); status moved to CLOSING_INITIATED
  before/after the retained guard produced a 2nd save; saves held `['db_lock']` only instead of
  `['lock','db_lock']`. GREEN: 10/10 RC0 (5 new tests incl. lock-order/no-network tracker).
  Checks: 5 suites (guard_boundaries, risk_budget, reconciliation, wallet_sync_sl_recovery,
  shadow_wallet_runtime) 123 tests RC0; ruff check RC0; ruff format --check RC0 (304 files); mypy
  RC0 (139); check_no_silent_pass OK. PAPER/SHADOW untouched (`_ensure_hard_sl_attached` exits
  early). Rule added to `docs/engineering/memoria-tecnica.md`. T5b/T5c, full suite, commit pending.
- L26: Native review `review-1fe29cf2ee213de2` of T2 commit `70b1591` (base `82b9806`, worktree
  `/tmp/pbot-review-t2`) returned correction_required with seven corroborated blocking findings:
  R1-retained-stop-save-race, R3-retained-save-race, R3-crossed-budget-stop,
  R3-false-over-budget-halt, R3-false-protection-report, R3-negative-wallet-stop,
  R3-orphan-inflight-stop. Native correction budget: 200 diff lines. Independent read-only
  diagnosis (static, no reproduction) estimated 350-600 diff lines with durable tests, so no
  native correction plan was submitted and the lineage stays open, unapproved. User selected,
  verbatim: "Corregir T2 fuera de esta revisión (recomendado)". Opened T5 (S9). Non-blocking,
  out of scope: R3-rounded-stop-budget-coverage (adapter-level rounding of the accepted trigger).
- L25: T3 advisories closed (R3-001 non-finite final risk, R1-absolute-stop-distance).
  R3-001 root cause: `core/trade_entry.py` derived the final risk inline
  (`float(amount) * abs(float(price) - float(sl_val))`) and compared it as
  `final_risk_usd > risk_budget_usd * (1.0 + 1e-9)`; with `NaN` that comparison is `False`, so a
  non-finite risk figure passed the veto instead of failing closed. Fix: one derivation helper
  `_final_nominal_risk_usd(amount, price, sl_val)` (used only for `final_risk_usd`) and the risk
  figure now joins `_real_invalid_inputs` at the final REAL site, i.e. it is validated as a
  financial input (finite and positive) as part of the comparison. Contract unchanged where it
  already existed: a finite over-budget risk keeps `FINAL_RISK_BUDGET_EXCEEDED` / event
  `REAL_RISK_BUDGET_VETO`, every other invalid field keeps `REAL_RISK_INPUT_INVALID` with its
  field list, and a non-finite risk returns the same `REAL_RISK_INPUT_INVALID` event with
  `invalid_fields: ["final_risk_usd"]` and `site: "final"` (no order, pending intent dropped,
  signal `VETOED`). With `MAX_RISK_USD` enabled an infinite figure is still owned by the earlier
  `FINAL_RISK_TOO_HIGH` guard, reason name unchanged. R1 root cause: `_real_stop_distance` used
  `abs(entry - stop)`, so a contradictory stop passed as a positive distance. Direction
  convention verified in the code before choosing it: `RiskEngine.get_exit_levels`
  (`core/risk_engine.py`) derives `entry * (1 - dist)` for BUY and `entry * (1 + dist)` for SELL,
  and the triple_tf polarity guardrail (`core/trade_entry.py:558-564`, comment "Para BUY, el SL
  DEBE ser estrictamente inferior... Para SELL... estrictamente superior") fixes it the same way
  - BUY stop BELOW the entry, SELL stop ABOVE it. Fix: `_real_stop_distance(price, sl_val, side)` returns `None` when
  `BUY and stop >= entry` or `SELL and stop <= entry`, and both REAL call sites (sizing and
  final) pass `side`; `stop == entry` keeps today's outcome (a zero distance was already invalid,
  now reported as the same `stop_distance` field). Unknown/lower-case sides normalize through
  `normalize_trade_side`, so no currently valid REAL case is rejected. Tests added to
  `tests/test_real_final_risk_budget.py` (24 -> 24 tests, 4 new: 20 pre-existing untouched):
  `test_real_stop_on_wrong_side_of_entry_is_rejected` (BUY+101 and SELL+99 subtests:
  `REAL_RISK_INPUT_INVALID`, `stop_distance`/`site=sizing`, no order, no persisted intent),
  `test_real_stop_on_correct_side_keeps_the_same_order` (BUY 99 and SELL 101 place the identical
  `create_precision_order` args and HARD SL price), `test_paper_and_shadow_ignore_the_real_stop_side_rule`
  (PAPER, SHADOW and SHADOW+mirror store the same contradictory stop with no REAL veto event:
  PAPER/SHADOW untouched) and `test_real_non_finite_final_risk_fails_closed` (NaN, 0.0, -1.0, and
  inf with the USD cap disabled: `REAL_RISK_INPUT_INVALID` / `final_risk_usd` / `site=final`, no
  order, no budget-veto event; plus the guard-ordering pin that inf with `MAX_RISK_USD` enabled
  stays `FINAL_RISK_TOO_HIGH`). Honest limit: a non-finite risk is not reachable from validated
  inputs (amount/price/stop are finite positive before this guard), so the NaN is injected at the
  single derivation boundary with the sizing engine returning a finite amount - defense in depth
  of the same class as L21's non-finite notional. RED observed on the base code (scratch run with
  `core/trade_entry.py` restored from HEAD): 7 failures of 24, both contradictory directions and
  the injected NaN/0.0/-1.0 risks returned `OK` with the order placed. GREEN after: 24/24 RC0.
  Verification: tests.test_real_final_risk_budget 24, tests.test_advanced_runtime_flows 11,
  tests.test_execute_order_coverage 62, tests.test_ttf_entry_guardrails 26,
  tests.test_risk_engine_methods 20 = 143 tests, all rc=0; `ruff check core/ tests/ tools/` RC0;
  `ruff format --check core/ tests/` RC0 (304 files); `tools/check_no_silent_pass.py` OK;
  `MYPYPATH=. ./.venv/bin/mypy --explicit-package-bases core/` RC0 (139 sources). Preventive rules
  recorded in `docs/engineering/memoria-tecnica.md` (derived figures validated before comparison;
  REAL stop distance is directional, never `abs`). Full suite, commit and independent review
  remain parent-owned.
  Risk: item 2 (risk guards), item 3 (shared entry behavior).
- L24: T2 fourth-pass residual closed (post-place guard-to-save gap) + verifier durable file.
  Root cause: `core/bot_wallet_sync.py` re-validated the adoption window with
  `_adoption_boundary_open` right after `place_hard_sl` returned, then validated the ACK and
  saved under `bot.db_lock` outside any `bot.lock`. The gap holds CPU-only work, but a
  `close_trade` completing there (delete under `bot.lock`, then `delete_active_trade_state`
  under `bot.db_lock`) was followed by a save that re-wrote the deleted row as OPEN while
  `active_trades` no longer held it: resurrected LOCAL row plus an orphan reduce-only stop on
  the next sync (`LOCAL_TRADE_MISSING_BUT_PROTECTION_EXISTS`). Fix: new
  `_save_post_place_sl_if_window_open` performs the identity re-check and the write inside ONE
  `bot.lock` acquisition with `bot.db_lock` nested (ascending order, no network in either
  lock), so a pop that happens before the check skips the write and logs the same
  "trade cerrado durante la colocación del HARD SL" message, while a pop after the check forces
  the close's own DB delete to remove the row we just wrote. The OPEN half of the window stays
  scoped to the adoption path (`require_open=guard is not None`): the shared section-A repair
  path must still persist a successful retry from `HARD_SL_UNPROTECTED`, and identity alone is
  what excludes a closed trade. Section-A repair flow, the other saves and every boundary are
  otherwise untouched (`_adoption_window_open` gained only the keyword). RED-first test
  `test_close_trade_after_post_place_guard_is_not_resurrected`
  (`tests/test_adoption_risk_budget.py`) patches `_adoption_boundary_open` so the close lands
  after the guard returns True and before the save: on the old code the probe recorded 3 saves
  (`['BTC/USDT','BTC/USDT','BTC/USDT']`, the last carrying `sl_exchange_order_id='sl-new'`) and
  a `cancel_order('sl-weak')`; GREEN after the fix records the 2 pre-place saves only, no
  `sl-new`, no cancel, one `delete_active_trade_state`, and the close log. Verifier's durable
  `tests/test_adoption_guard_boundaries.py` landed verbatim and passes 5/5 (happy path with all
  seven boundaries, retained-stop adoption, cancel-after-validated-place, close-after-place,
  close at each boundary) with no assertion adjusted; its content kept 5 tests, the same 7
  boundary strings and the same expected call sequences, and the parent then decided the project
  gates win over literal whitespace, so `ruff format` plus its E701/E702 split were applied to
  that file (formatting shape only, no test dropped or weakened). Verification: 7 required
  suites green (tests.test_adoption_guard_boundaries 5, tests.test_adoption_risk_budget 27,
  tests.test_wallet_sync_sl_recovery 31, tests.test_reconciliation 42,
  tests.test_shadow_wallet_runtime 13, tests.test_execution_safety 38,
  tests.test_real_final_risk_budget 20 = 176 tests, rc=0); mypy gate
  (core/config core/types.py core/bot_facade.py core/execution_adapters.py) RC0;
  `ruff check core/ tests/ tools/` rc=0; `ruff format --check core/ tests/` rc=0 (304 files);
  `tools/check_no_silent_pass.py` OK.
  Risk: item 2 (execution guards), item 3 (wallet/bootstrap protection contracts).
- L23: T2 second-pass verifier defects corrected (B2 one-shot guard + non-isolating test).
  B2 root cause: `core/bot_wallet_sync.py` re-validated the captured adoption once at section D
  entry, then performed `fetch_open_orders` inside `_classify_adopted_stops` and the whole
  `_ensure_hard_sl_attached` network/placement path before writing; a `close_trade` completing
  during that read still placed an orphan `HARD SL`, cancelled the stale stop and re-saved the
  deleted row as OPEN (3 saves), which later surfaces as
  `LOCAL_TRADE_MISSING_BUT_PROTECTION_EXISTS` HALT. Fix: one helper `_adoption_boundary_open`
  wraps `_adoption_window_open` with the boundary log, and it is consumed as an optional
  `guard(boundary) -> bool` at EVERY network/write boundary: section D entry, before and after
  the `_classify_adopted_stops` exchange read (returns the `_ADOPTION_WINDOW_CLOSED` sentinel),
  before each of the five `_ensure_hard_sl_attached` boundaries (registered-SL verification,
  stale-book read, repair clientOrderId reservation, replacement lookup, existing-SL adoption),
  before `place_hard_sl` and again right after it returns (a close in flight skips the save and
  both failure branches), before `_adopt_retained_hard_sl`'s save and before the superseded
  cancels. The guard is never active outside the adoption path (`guard=None` keeps the shared
  section A repair path byte-identical) and no lock is acquired across network calls: only
  `bot.db_lock` around the writes, as before. The over-budget report keeps its existing
  semantics (still emitted after a fail-safe status change) and is skipped only when the record
  is gone/replaced (`bot.active_trades.get(trade_key) is not trade`). New tests:
  `test_close_trade_during_section_d_network_read_places_nothing` (exact verifier fixture:
  `_stop_order("sl-weak",...)` at 96.0, first `fetch_open_orders` pops the trade and calls
  `delete_active_trade_state`, then returns the order) and
  `test_status_change_during_section_d_network_read_stops_write` (same boundary, STATUS variant:
  record still present but moved out of OPEN). RED observed before the fix: both failed with
  `[('place', 99.5), ('cancel','sl-weak')]`, and a probe of the same flow showed 3
  `save_active_trade_state` calls, all with status OPEN, while `active_trades` was already empty
  (row resurrected). GREEN after: tests.test_adoption_risk_budget 26/26 RC0. Non-isolating test
  fixed: `test_all_superseded_stops_cancelled_after_validated_place` now uses three weak stops
  (`sl-weak-a` 96.0, `sl-weak-b` 95.0, `sl-weak-c` 94.0), asserts `calls[0] == ("place", 99.5)`,
  `sorted(calls[1:])` equals the three cancels, `cancel_order.call_count == 3` and
  `sl_exchange_order_id == "sl-new"`; the 2-stop version stayed green with the cancel loop
  reverted to `[:1]` because the repair path already cancels the owned stop. Isolation proof:
  the same test run against a scratch copy of `core/reconciliation.py` with
  `for order in (superseded_stops or [])[:1]:` FAILS with `sl-weak-c` uncancelled
  (`[('cancel','sl-weak-a'),('cancel','sl-weak-b')]` != the three cancels). Verification:
  tests.test_adoption_risk_budget 26 OK rc=0, tests.test_reconciliation 42 OK rc=0,
  tests.test_wallet_sync_sl_recovery 31 OK rc=0, tests.test_shadow_wallet_runtime 13 OK rc=0,
  tests.test_execution_safety 38 OK rc=0, tests.test_real_final_risk_budget 20 OK rc=0
  (170 total, rc=0); mypy gate (core/config core/types.py core/bot_facade.py
  core/execution_adapters.py) RC0 plus `core/bot_wallet_sync.py` RC0; ruff check core/ tests/
  tools/ RC0; ruff format --check core/ tests/ RC0; tools/check_no_silent_pass.py OK. Full suite
  left to the parent. Preventive rule recorded in `docs/engineering/memoria-tecnica.md`: a
  post-lock adoption re-validates at every network/write boundary, not once.
  Risk: item 2 (execution guards), item 3 (wallet/bootstrap protection contracts).
- L22: T2 verifier defects corrected (3 blockers + coverage 4-8). B1 root cause:
  `core/bot_wallet_sync.py:631-655` `_find_superseded_hard_sl_order` decided retention through
  `_hard_sl_order_covers_trade` (`core/bot_wallet_sync.py:69`, client-id mismatch at 87-91), so
  an external stop tighter than the budget stop but carrying a `clientOrderId` was superseded,
  replaced and then cancelled; bootstrap already used the trigger level. Fix: the shared
  bootstrap classifier `_classify_orphan_stops`/`_cancel_superseded_orphan_stops` is now public
  (`classify_adoption_stops`/`cancel_superseded_adoption_stops`, `core/reconciliation.py:147`
  and :355) and the wallet uses it through `_classify_adopted_stops`
  (`core/bot_wallet_sync.py:633`); an adequate stop is retained with `_adopt_retained_hard_sl`
  (:670, records id + clientOrderId, places/cancels nothing) and every weaker stop is cancelled
  only after the validated replacement (`_cancel_superseded_stops_after_replacement`, :692).
  B2 root cause: section D (`core/bot_wallet_sync.py:1066`) iterated the captured dicts with no
  re-validation, so a `close_trade` between C and D could place a HARD SL and re-save the
  deleted row as OPEN. Fix: `_adoption_window_open` (:719) requires
  `bot.active_trades.get(trade_key) is trade` and status OPEN before any network/DB write.
  B3 root cause: `core/trade_entry.py:1113` called `float(risk_fraction)` on `Any | None`.
  Fix: narrow once with `_optional_positive_finite_float` and return the same
  `REAL_RISK_INPUT_INVALID` veto when it is None (:1107-1112); no blanket ignore.
  RED observed before the fixes: tests.test_adoption_risk_budget 5 failures (wallet
  clientOrderId retention: `[('place', 99.5), ('cancel','sl-manual')]`; two weak stops: only
  `sl-weak-a` cancelled; close_trade window: `[('place', 99.5)]` and a second DB save; status
  no longer OPEN: `[('place', 99.5)]`) and mypy 1 error. GREEN after: 24/24 RC0. Coverage:
  (4) trigger-level retention with clientOrderId pinned in BOTH WalletAdoptionRiskBudgetTest and
  BootstrapAdoptionRiskBudgetTest; (5) closed-trade window plus the status variant; (6) two
  weak stops both cancelled once after one validated place; (7) `_compute_orphan_sl` percentage
  branch stays reachable and observable through bootstrap with the ticker failing: percentage
  1% (99.0) tighter than the budget stop (97.5) is adopted, and the 2% fallback (98.0) looser
  than the budget stop (99.8) is capped by it; (8) `plan_adoption_stop` at-budget equality is
  not over budget while one tick over is. Mixed-config advisory: PAPER_MODE=True with a
  real-capable adapter moving the adopted stop 98.0 -> 99.8 is acceptable and needs no guard -
  the new value is TIGHTER (more protective) and inside the combined budget, the old 98.0 was
  the unbounded legacy candidate that S2 forbids, `plan_adoption_stop` never loosens an
  existing candidate (it only tightens via `preferred_stop`), and unbounded balance inputs still
  fall back to the legacy stop. Verification: tests.test_adoption_risk_budget 24 OK rc=0,
  tests.test_reconciliation 42 OK rc=0, tests.test_wallet_sync_sl_recovery 31 OK rc=0,
  tests.test_shadow_wallet_runtime 13 OK rc=0, tests.test_execution_safety 38 OK rc=0,
  tests.test_real_final_risk_budget 20 OK rc=0 (168 total, rc=0); mypy gate
  (core/config core/types.py core/bot_facade.py core/execution_adapters.py) RC0;
  ruff check core/ tests/ tools/ RC0; ruff format --check core/ tests/ RC0;
  tools/check_no_silent_pass.py OK. Full suite left to the parent.
- L20: Parent approved (option 1) updating ONLY the three stale adoption fixtures in
  tests/test_reconciliation.py, on condition each keeps testing its original behaviour and pins
  Config.RISK_PER_TRADE_PCT/MAX_RISK_USD. Edits: (a) ReconciliationTest.
  test_adopts_exchange_orphan_reusing_existing_stop now uses an existing trigger of 2998.0,
  tighter than the budget stop 2997.6, so it still proves RETENTION (existing stop id/client id
  reused, `place_hard_sl` never called) - not repurposed as a supersede test; (b)
  OrphanAdoptionTest.test_orphan_adopted_with_dynamic_sl expects the derived budget stop
  (3000 - min(100 * RISK_PER_TRADE_PCT, MAX_RISK_USD) / 0.5 = 2997.6) and asserts that derived
  value, so it still tests the dynamic/derived stop, not a literal +/-5%; (c)
  OrphanAdoptionTest.test_orphan_fallback_to_fixed_percentage_when_ticker_fails keeps its name
  and ticker-failure branch, with a one-line comment that the fallback now derives from the
  budget, and expects 2997.6. Note recorded honestly: the old "fixed percentage" expectation
  (3000 * 0.98 = 2940) described pre-S2 behaviour; the ATR candidate (2941) is still computed
  as the preferred tighter stop but the budget caps it. All three pin RISK_PER_TRADE_PCT 0.012
  and MAX_RISK_USD 2.0, so they no longer depend on local config. Verification: tests.
  test_reconciliation 42 OK rc=0, tests.test_adoption_risk_budget 16 OK rc=0,
  tests.test_wallet_sync_sl_recovery 31 OK rc=0, tests.test_shadow_wallet_runtime 13 OK rc=0,
  tests.test_execution_safety 38 OK rc=0; ruff check and format --check rc=0 on the four touched
  Python files; tools/check_no_silent_pass.py OK. T2 preservation suite is green; independent
  verification and commit still pending.
- L19: T2 worker implemented budget-bounded adoption (S2/S3, under S5/S6). Sites before:
  core/bot_wallet_sync.py:823-886 (literal +/-5% stop at 841-845, `_ensure_hard_sl_attached`
  called inside `bot.lock`) and core/reconciliation.py:439-620 (`_compute_orphan_sl` ATR/percentage
  stop at 486, `_find_existing_orphan_stop` at 523, placement at 561). After: wallet adoption
  stays in section C but only builds/persists the record (core/bot_wallet_sync.py:897-975) and
  protects outside the lock via `_adopt_trade_protection`
  (core/bot_wallet_sync.py:658-700, called at 980); bootstrap adoption is
  core/reconciliation.py:666-908. Shared helpers in core/reconciliation.py: `plan_adoption_stop`
  (budget stop from `combined_risk_budget_usd`, one-tick floor, `required_stop`/`achievable_stop`/
  `over_budget`, `None` for unusable inputs), `adoption_risk_budget_details`,
  `halt_adoption_risk_budget` (HALT + event `ADOPTION_RISK_BUDGET_EXCEEDED` + manual review),
  `_classify_orphan_stops` (replaces `_find_existing_orphan_stop`; retained vs superseded),
  `_cancel_superseded_orphan_stops` (create -> validate -> cancel) and `_adoption_risk_balance`.
  Wallet records the superseded stop id so the existing repair path places+validates first and
  cancels after. RED (16 new tests in tests/test_adoption_risk_budget.py): 9 failures of 15 then
  (over-budget HALT, budget stop x2, supersede order x2, wallet fail-safe assertion); the
  already-green ones were the retention, bootstrap fail-safe, invalid-replacement and PAPER/SHADOW
  regressions. GREEN: 16/16 RC0. Preservation RC0: test_wallet_sync_sl_recovery 31,
  test_shadow_wallet_runtime 13, test_execution_safety 38, test_recovery_drill 2,
  test_hard_sl_priority 6, test_chaos_matrix 2, integration testnet SL-repair 2 skipped (opt-in).
  tests.test_reconciliation 42 tests: 3 stale fixtures fail and need a parent decision because the
  file is outside T2's allowed edit surface - test_orphan_adopted_with_dynamic_sl (2997.6 budget
  stop vs 2941 ATR), test_orphan_fallback_to_fixed_percentage_when_ticker_fails (2997.6 vs 2940) and
  test_adopts_exchange_orphan_reusing_existing_stop (existing 2945 is now weaker than the budget
  stop, so it is replaced instead of retained). Ruff check/format RC0 on the three touched Python
  files; tools/check_no_silent_pass.py OK. RESOLVED in L20: parent approved updating only those
  three fixtures; tests.test_reconciliation is now 42/42 OK rc=0 and every T2 preservation suite
  is green. Independent verification and commit pending.
- L18: T3 worker implemented the final REAL budget veto. New `combined_risk_budget_usd` in
  core/risk_engine.py (pure min(balance*pct, enabled MAX_RISK_USD)); `calculate_position_size_by_stop`
  now calls it (same arithmetic). core/trade_entry.py: REAL-only (`not is_shadow and not PAPER_MODE`)
  fail-closed `REAL_RISK_INPUT_INVALID` (balance None/non-finite before the balance*leverage line,
  price after the ticker refresh, stop/stop distance/amount after sizing and multipliers, before any
  pending intent) and `FINAL_RISK_BUDGET_EXCEEDED` + event `REAL_RISK_BUDGET_VETO` after the existing
  FINAL_RISK_TOO_HIGH guard (relative slack 1e-9 for float rounding only). Zero/negative balance
  keeps `INSUFFICIENT_BALANCE_MIN_NOTIONAL`; amount <= 0 keeps `SIZE_ERROR`. Similarity search order,
  PAPER/SHADOW paths and config keys untouched. RED (14 new tests in
  tests/test_real_final_risk_budget.py): 13 failures + 5 errors, preserved tests already green.
  GREEN: 14 tests OK. Shared suites OK: risk_engine_methods 20, risk_position_sizing 10,
  risk_policy 16, ttf_entry_guardrails 26, execute_order_coverage 62, runtime_safety_regressions 9,
  risk_sizing_properties 2, execution_and_update 10, graceful_shutdown 3, regression_flows 20.
  RESOLVED (parent-approved fixture edit, see T3 line): tests.test_advanced_runtime_flows.test_execute_order_tracks_partial_fill_state (REAL, balance
  500, stubbed sizing risk $10, MAX_RISK_USD pinned 20) now returns FINAL_RISK_BUDGET_EXCEEDED
  because the budget is min(500*1.2%, 20) = $6; the fixture is oversized for the new rule and lives
  outside T3's allowed edit surface. It needs a parent-approved fixture edit, not a code change.
- L17: R8 merged into this feature as S8 and covered by T3: R8 is the same invariant as S4/T3
  seen from the minimum-order side (min-notional forcing REAL risk above the combined budget).
  `odd/tasks/runtime-safety-full.md` R8 line now points here; no other line there changed.
- L16: Runner prerequisite satisfied: commit 4ac9a24 ("test(isolation): confine offline checks
  to public sources and scratch") adds scripts/run_offline_isolated.py and
  tests/test_offline_isolated_runner.py; fix 2fb7dad tolerates unstaged deletions. The full unit
  suite (1732 tests) has run repeatedly in this environment with SNIPER_DISABLE_FILE_TELEMETRY=1.
  T4 is DONE and T2 is unblocked (BLOCKED -> PENDING). Pre-existing L14 baseline exception kept.
- L15: User said, verbatim: "vamos hacer lo del bot lo demas lo dejamos por fuera por ahora" and
  then selected, verbatim: "T2 + T3 + R8: tope de riesgo en REAL (recomendado)". Scope for the
  next implementation: T2, T3 and R8 (as S8); other work stays out for now. No code changed here.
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
- L21: Verifier gap closed (non-finite notional, defense-in-depth): the final REAL
  `_real_invalid_inputs` call now also validates `notional=calculated_position_size`, so a
  defective sizing engine returning a finite amount with a NaN/inf notional is vetoed with
  `REAL_RISK_INPUT_INVALID` (site final, invalid_fields ["notional"]) instead of placing an
  order. New test `test_real_non_finite_notional_fails_closed`: RED 2 subtests 'OK' (order
  placed) -> GREEN 20/20 RC0; `tests.test_advanced_runtime_flows` 11/11 RC0; a scratch revert of
  the notional check reintroduces only that failure. Not reachable from validated inputs, so no
  reachable REAL/PAPER/SHADOW behaviour changes.
- L30: T6 implemented (seven advisories of `review-bbad76bb8fae6328`, one unit, RED first):
  (1) `_reconcile_orphan_stop_after_close` requires a non-empty fetched id before cancelling
  (`R2-001`); (2) a verified orphan whose status is terminal is resolved with
  `ORPHAN_INFLIGHT_STOP_ALREADY_TERMINAL`, no halt and no cancel (`R3-orphan-terminal-status-halt`,
  `R4-001`); (3) new `_provable_orphan_client_id` is the single provenance rule: the recorded coid
  counts only when the recorded exchange id is that exact order and it outranks the pending repair
  reservation; the exchange order's own coid is never usable (`R1-own-coid-invariant`,
  `R1/R3-coid-precedence`); (4) an occupied `trade_key` in bootstrap skips only that record, is not
  counted as adopted, and leaves a visible `BOOTSTRAP_ADOPTION_KEY_CONFLICT` snapshot + event
  without halting the pass (`R1-bootstrap-conflict-skip`, `R2-002`); (5) the guarded owned-stop
  persist skip reconciles the superseded stop when a coid is provable and otherwise reports it as
  partial protection instead of halting on an unverifiable identity (`R4-002`); (6) the invariant
  is pinned by tests, not prose; (7) `_trigger_reference_price` uses the fresh live ticker close
  (last price, what a STOP_MARKET triggers on) and falls back to the position mark when the feed is
  absent, stale or the bot has no price lock (`R1-markprice-not-exchange-trigger-reference`).
  New tests: 6 in `tests/test_adoption_guard_boundaries.py` (T6ReviewFollowUpTest), 1 in
  `tests/test_reconciliation.py` (BootstrapAdoptionConflictTest, conflict injected between the DB
  snapshot and the retained-stop write, which is the only way that race is reachable), 2 in
  `tests/test_adoption_risk_budget.py` (WalletTriggerReferenceTest). RED observed: 2 failures + 1
  import error before the code existed. One existing expectation kept as-is on purpose: the wallet
  "status moved before the guard" case still asserts no HALT, because the superseded stop in that
  fixture is external and therefore has no provenance to cancel by; the new sibling test pins that
  half explicitly. Gates: 163 focused tests RC0; full block 1855 tests OK (skipped=5) 517s,
  coverage 82%, compileall/ruff/ruff-format/mypy (139 files)/check_no_silent_pass/contracts/
  chaos 8-of-8/recovery-drill all RC0. Diff: 5 files, ~490 inserted lines (core ~165, tests ~350).
  L30 addendum (independent verification PASS on all seven, three test gaps closed): the verifier
  found that reverting site 1 (the existing-stop skip) to its T5b shape
  (`_order_client_id(existing_sl) or pending_coid`) left every test green, so that wiring was
  unguarded; `test_existing_stop_skip_reconciles_only_a_provable_identity` now drives
  `_ensure_hard_sl_attached` to that exact skip with an exchange order carrying a coid the bot
  recorded and a recorded exchange id naming a different order, and it fails under that revert
  (cancelled by `BOT-RECORDED` instead of failing closed). The R4-002 "report it" half now asserts
  the `protección parcial` log line, which was unasserted. Accepted non-blocking: the `adopted`
  counter miscount on conflict is externally unobservable (it only feeds a summary log printed when
  a counter is non-zero), and the conflict path skips `halt_adoption_risk_budget` because it returns
  before the over-budget halt, consistent with "skip only that record". The verifier's scratch full
  run had 6 `test_offline_isolated_runner` errors from the missing scratch `.venv` (environment, not
  code); the real repository block stayed 1855 tests OK.
- L31: T6 committed as `78907d3` (one unit) and natively reviewed: lineage
  `review-a69ce321a0cef457`, tier high, four lenses (risk, resilience, readability, reliability),
  reviewers glm-5.3 / glm-5.3-flash / deepseek-v4.1-flash / glm-5.3-flash, all `stopReason: stop`,
  total cost about US$0.23, state approved and the acknowledgement burned the authority. Seven
  non-blocking advisory findings were admitted and opened as T7 (above); under the review contract
  they are later work and never a reason to re-run this candidate. The reviewer of the reliability
  lens confirmed the touched surfaces are pinned; two of its advisories targeted this document's own
  accounting, which is corrected here. Before the review, independent verification PASSed all seven
  T6 items by reversal and its three test-gap findings were closed (existing-stop wiring, the R4-002
  report half, and the log assertion).
- L32: T7 implemented in one unit (`core/bot_wallet_sync.py`, `core/reconciliation.py` plus two
  test files; 227 inserted lines, 4 new tests). Decisions and evidence: (1) the bootstrap conflict
  branch records `key_conflict: True` and, when the retained stop is over the adoption risk budget,
  halts through `halt_adoption_risk_budget` with the same call shape as the non-conflict path
  (`protection_verified=True`, `source="bootstrap_reconciliation"`, `retained_trigger`), so a
  contended key stops the adoption but never the budget enforcement; the within-budget conflict
  still only skips. (2) `_provable_orphan_client_id` docstring now states the real contract (recorded
  coid only on an exact exchange-id match, otherwise the pending reservation as a weaker claim); no
  behavior change, which is why it has no RED. (3) `_trigger_reference_price` tries four key forms
  (as given, slash-stripped, and both with the settlement suffix stripped), so `BTC/USDT:USDT`
  finds `BTCUSDT`. (4) An explicit `WS_TICKER_MAX_AGE_SECONDS = 0` means nothing is fresh; only
  None or non-numeric falls back to 15.0. (5) Freshness is `0.0 <= age <= max_age`, so a wall-clock
  stamp (negative age) fails closed to the mark. (6) When the live map is populated but nothing
  matches, one line names the symbol and the mark fallback, making the degradation observable.
  RED observed: ticker key form `100.0 != 101.0`; zero window `101.0 != 100.0`; future stamp
  `101.0 != 100.0`; conflict over-budget `False is not true`. GREEN: `T6ReviewFollowUpTest` +
  `BootstrapAdoptionConflictTest` 11 tests OK; five focused suites 25/44/54/31/13 OK; ruff check and
  ruff format RC0 (304 files); mypy 139 files RC0. Independent verification and commit pending.
- L33: T7 committed as `f528816` and natively reviewed: lineage `review-0a3bb3afcc81b98a`, tier
  high, four lenses, reviewers glm-5.3 / glm-5.3-flash / deepseek-v4.1-flash / glm-5.3-flash, all
  `stopReason: stop`, cost about US$0.14, approved, acknowledgement burned the authority. One
  transport incident on the way: the first relay died with `terminated: read ETIMEDOUT` on the
  resilience reviewer after 246 s with 0 admitted slots; fresh STATUS reoffered the same four
  bindings and a single resubmission completed all four, exactly the documented recovery (fresh
  STATUS, only reoffered bindings, never a replay). Eight non-blocking advisories were admitted and
  opened as T8. Before the review: independent verification PASSed all five behaviors by reversal
  (conflict halt, key forms, zero window, negative age, degradation log) and found the one gap it
  left, "no log when the live map is empty", which is now pinned by
  `test_no_degradation_log_when_the_live_map_is_empty` and fails under `if prices:` -> `if True:`.
- L34: T8 implemented in one unit (`core/bot_wallet_sync.py`, `core/reconciliation.py` plus two test
  files; 296 inserted lines, 5 new tests). Decisions and evidence: the degradation line is now a
  latched state transition per symbol (`ticker_reference_degraded_symbols`, entered once, silent
  while degraded, re-armed by a fresh hit, cleared at 1000 symbols) instead of a per-call print; an
  explicit zero or negative freshness window returns the mark BEFORE any comparison, so an age of
  exactly 0.0 is no longer accepted while the comment says nothing is fresh; a fresh hit coming from
  a settlement-stripped key of a settlement-suffixed symbol logs the key used and the dropped
  suffix, making the cross-instrument reference observable instead of silent; the two 15.0 literals
  became `_WS_TICKER_MAX_AGE_DEFAULT_SECONDS`; the adoption-over-budget halt is one helper
  `_halt_over_budget_retained_stop` used by both the conflict and the normal branch; and a new test
  pins that a within-budget contended trade_key leaves `halt_system_active` False. RED observed:
  three degradation lines for three degraded calls (`3 != 1`); the bounded-set assertion
  (`'BTC/USDT:USDT' not found in {1000 OLD symbols}`); zero window accepting age 0.0 (`101.0 !=
  100.0`); no cross-instrument line (`False is not true : []`). GREEN: five focused suites 173
  tests OK; ruff check/format RC0 (304 files); mypy 139 files RC0. Independent verification and
  commit pending. Out-of-scope note for a later item: `core/bot_cycles.py` repeats the same 15.0
  literal and was left untouched by design (outside this unit's surfaces).
- L35: T8 committed as `9c99183` and natively reviewed: lineage `review-52280e87d788e9fd`, tier high,
  four lenses, reviewers glm-5.3 / glm-5.3-flash / deepseek-v4.1-flash / glm-5.3-flash, all
  `stopReason: stop`, cost about US$0.05, approved, acknowledgement burned the authority. Seven
  non-blocking advisories admitted and opened as T9. The two that matter: the cross-instrument notice
  is per-call rather than latched (same defect class this unit fixed for the degradation line), and
  the bounded latch clears wholesale on eviction, which re-logs every still-degraded symbol. Both are
  observability churn only; neither changes a returned price or an enforcement decision. The third is
  a decision still open: a settlement-stripped spot key is accepted as a perp trigger reference, now
  visible instead of silent. Implementation before review: worker completed with RED first (4
  observed failures), five focused suites 173 tests OK, ruff check/format and mypy 139 files RC0.
- L36: T9 implemented and decided in one unit (`core/bot_wallet_sync.py` plus one test file; 92
  inserted lines, 3 inverted tests). DECISION on `R1-crossmarket-reference-still-used`: a
  settlement-stripped key is a different instrument, so it is never used as a trigger reference.
  `_trigger_reference_price` now consults only the symbol as given and the same symbol with "/"
  removed; the `settlement_stripped_keys` set and the cross-instrument notice are deleted, which
  closes `R3-001`/`R4-001` by removal rather than by latching a symptom, and the fallback to the
  position's own `markPrice` is strictly the right instrument. Latch bound: reaching
  `_TICKER_DEGRADED_SYMBOLS_MAX` now evicts ONE arbitrary member (`set.pop()`) instead of clearing
  the set, so the other latched symbols stay latched and silent while the bound still holds; the
  docstring states that contract including the single possible re-entry after an eviction
  (`R1-latch-clear-relog`, `R3-002`, `R4-002`, `R2-001`). The three tests that pinned the old
  behavior were inverted, not deleted: different-instrument keys are rejected with the mark
  returned and no cross-instrument line, and the latch keeps 999 symbols latched through an
  eviction. RED observed: `101.0 != 100.0` twice and `0 != 999`. GREEN: five focused suites 173
  tests OK; ruff check/format RC0 (304 files); mypy 139 files RC0. This intentionally reverses the
  T7 cross-instrument visibility in favor of rejecting the other instrument, which is the safer
  rule for a REAL protective stop reference. Independent verification, commit and review pending.
- L37: T9 committed as `ad05ab6` and natively reviewed: lineage `review-de0d978f3739ff81`, tier high,
  four lenses, reviewers glm-5.3 / glm-5.3-flash / deepseek-v4.1-flash / glm-5.3-flash, all
  `stopReason: stop`, cost about US$0.04, approved, acknowledgement burned the authority. The
  decision it carried is now explicit in code: a settlement-stripped key is a different instrument
  and is never a perp trigger reference; the position mark is the right fallback. Six advisories were
  admitted: one was a real test-quality hole (the rejection asserted the absence of the substring
  "settlement", which any differently-worded warning would satisfy) and is closed in the test-only
  commit `57de77d`; the other five are accepted as known state in T10. This ends the review chain by
  decision: publishing the branch is the remaining human call, and T1 independent verification and
  T10 testnet keys remain the only other open items on this feature.
- L38: T1 independent verification completed (test-only unit, 936 inserted lines, no core change).
  Phase A in `tests/test_execution_safety.py`: a 39-row direct-call matrix for
  `hard_sl_trigger_adequate` (exact, tighter and one-tick-off triggers accepted; laxer, a real
  distance disguised as float noise, non-finite/zero/negative/missing, contradictory identity,
  top-level vs `info` source, invalid target/tick/side rejected) with exact (ok, reason) verdicts, a
  21-row matrix for `hard_sl_protective_order` (sides, type including an `info`-only type, the
  reduce-only variants, `closePosition=True` still structural, foreign id/coid still structural at
  the pure level), and a deterministic emergency-chase fixture with explicit market price proving
  protective stops are retained and never cancelled while non-protective ones are not. Phase B in
  `tests/test_adoption_guard_boundaries.py`: a 15-row parity test asserting `_hard_sl_order_covers_
  trade` rejects every case the pure validator rejects, consumer-only strengthening (foreign
  identity, partial amount, amount from position info, `closePosition` waiving only the amount
  check), `_find_verified_hard_sl_order` returning the order only when coverage holds (weak trigger,
  partial size or foreign identity -> None without halt; fetch failure -> HALT; PAPER/shadow never
  fetch), and deterministic retention fixtures for `_ensure_hard_sl_attached` (entry 100.0, SL 99.5,
  size 10.0, tick 0.01, no clock) where a verified fallback built by the production
  `most_protective_verified_stop` is retained without cancel or emergency close, an unverified
  partial stop is not credited and the -2021 fail-safe flatten fires, and a non-covering recorded
  stop is repaired create-validate-cancel. Authoring mistake caught by the worker: a row asserting
  `closePosition` waives the TRIGGER rule was wrong (it waives only the amount check) and moved to
  the parity list. Gates: phase files 79 tests OK, five focused suites 181 tests OK, guardian hard-SL
  6 OK, ruff check/format RC0 (304 files), mypy 139 files RC0. Nothing in core changed, so no native
  review was due; committed and pushed.
