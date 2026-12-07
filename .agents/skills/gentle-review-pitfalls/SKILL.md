---
name: gentle-review-pitfalls
description: "Trigger: driving native review here — gentle_review candidate scope, baseRef, escalate vs lenses, requestContextPath, review worktree, relay timeout, transport failure. Apply the eleven observed review traps before starting or recovering a review."
license: Apache-2.0
metadata:
  author: gentleman-programming
  version: "1.0"
---

# Gentle Review Pitfalls

## Activation Contract

Load before `gentle_review` START/STATUS/capture here and when a review fails or stalls. Not for Judgment Day, review-mode or consent choices, or RDD provider defects.

## Hard Rules

1. **One commit per candidate.** The accumulated branch returns `lens_context_budget_exceeded` (3 attempts); retrying cannot succeed — split into smaller reviewable commits.
2. **Resolvable `baseRef`.** Accepted: `HEAD`, a full 40/64-char commit id, or a ref name; an abbreviated id returns `base-ref-unresolvable`.
3. **Single commit via detached worktree.** Worktree at that commit, `workspaceRoot` = the worktree, `baseRef` = its parent's full SHA, `committedOnly: true`.
4. **Context outside the candidate.** `requestContextPath` must not name a file the candidate modifies, or the run returns `request-context-requires-fresh-review`.
5. **Never pair `escalate` with `lenses`.** It returns `lenses-invalid` and no lineage. `escalate` alone makes the review due and the provider selects all four lenses.
6. **Match the relay bound.** A 174 KB prompt missed 1,049,169 ms by 68 ms; ~63 KB completes; another attempt hit `read ETIMEDOUT` at ~626 s. Raise `GENTLE_PI_REVIEW_RELAY_PI_TIMEOUT_MS` (ceiling 7,200,000) or shrink the candidate.
7. **Recreate a vanished worktree.** `/tmp` worktrees can be cleaned; a later STATUS fails "is not an existing directory". Recreate at the same path and commit, then request fresh STATUS.
8. **Recover captures via fresh STATUS.** After a transport failure, request fresh STATUS and submit only the reoffered bindings; never replay a capture from transcript memory.
9. **Reroute a reasoning-exhausted lens.** A reviewer can emit no verdict after spending everything on reasoning (`stopReason: length`, 128k output, twice). Reroute to more ceiling or less reasoning; do not retry.
10. **Verify a mistaken finding's neighbourhood.** A reviewer can be wrong about the mechanism (two claims disproved) yet point at a real nearby defect; check the neighbourhood instead of dismissing it.
11. **Record the unreviewed branch-wide candidate.** Explicit human disposition can leave a branch-wide candidate permanently unreviewed while commits are reviewed individually; publishing may stay blocked. Surface it.

## Decision Gates

| Situation | Action |
| --- | --- |
| Choosing candidate scope | One reviewable commit; never the branch (1). |
| Selecting `baseRef` | `HEAD`, ref name, or full 40/64-char SHA; for one commit the parent's full SHA with `committedOnly: true` (2–3). |
| `escalate` vs `lenses` | `escalate` alone, provider picks the lenses; never both — `lenses-invalid`, no lineage (5). |
| `requestContextPath` requested | A file the candidate does not modify (4). |
| Capture transport failure | Fresh STATUS, then only reoffered bindings (8). |
| Worktree missing at STATUS | Recreate same path and commit, fresh STATUS (7). |
| Relay bound at risk | Raise `GENTLE_PI_REVIEW_RELAY_PI_TIMEOUT_MS` (max 7,200,000) or shrink (6). |

## Execution Steps

1. Resolve the target commit and its parent's full SHA, then create the detached worktree.
2. Start with `workspaceRoot`, `baseRef`, `committedOnly: true`, and a `requestContextPath` outside the candidate; apply the table before any retry.

## Output Contract

Report candidate commit, `baseRef`, worktree path, lenses or `escalate`, outcome or exact error code, recovery taken, and any permanently unreviewed candidate.

## References

- [references/relay-and-worktree-recovery.md](references/relay-and-worktree-recovery.md) — evidence and recovery detail.
