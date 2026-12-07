# Relay and Worktree Recovery Evidence

Observed while driving native review in this repository. Strings are quoted from provider output.

## Candidate scope

- Symptom: `lens_context_budget_exceeded` on the accumulated branch.
- Observed: 3 attempts, ~310 paths, no authority created.
- Provider cause text: retrying that candidate cannot succeed; split it into smaller reviewable commits.

## `baseRef` values

| Value | Accepted |
| --- | --- |
| `HEAD` | yes |
| full 40-char commit id | yes |
| full 64-char commit id | yes |
| ref name | yes |
| abbreviated commit id | no — `base-ref-unresolvable` |

Single-commit review: detached worktree at the commit, `workspaceRoot` = that worktree, `baseRef` = full SHA of the parent, `committedOnly: true`.

## Request context

`requestContextPath` naming a file the candidate modifies returns `request-context-requires-fresh-review`.

## Escalation and lenses

- `escalate` together with `lenses`: `lenses-invalid`, no lineage.
- `escalate` alone: review becomes due and the provider selects the lenses itself (all four).

## Relay bounds

| Case | Prompt size | Bound | Result |
| --- | --- | --- | --- |
| 2,149-line commit | 174 KB | 1,049,169 ms | missed the bound by 68 ms |
| Smaller candidate | ~63 KB | same mechanism | completes |
| Separate attempt | — | — | `read ETIMEDOUT` at ~626 s |

Levers: `GENTLE_PI_REVIEW_RELAY_PI_TIMEOUT_MS` (ceiling 7,200,000) or a smaller candidate.

## Recovery sequence

1. Transport failure during capture: request fresh STATUS; submit only the reoffered bindings. Never replay a capture from transcript memory.
2. Worktree under `/tmp` cleaned by the system: later STATUS fails with "is not an existing directory". Recreate at the same path and commit, then request fresh STATUS.

## Reviewer behaviour

- `stopReason: length` with the full 128k output spent on reasoning and no verdict (observed twice). Route that lens to a model with more ceiling or less reasoning instead of retrying.
- A reviewer can be wrong about the mechanism while still pointing at a real nearby defect: two claims were disproved in the delivered tree. Verify the neighbourhood rather than dismissing the finding.

## Unreviewed candidate

A branch-wide candidate can remain permanently unreviewed by explicit human disposition while its commits are reviewed individually. Publishing may stay blocked; report that consequence.
