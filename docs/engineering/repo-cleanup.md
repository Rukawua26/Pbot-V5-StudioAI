# Repo cleanup — measured audit (2026-12-08)

Before deleting anything, the debt was measured with evidence. The conclusion is
worth recording: **this repository is not dirty, it is full of decisions**. A
second repository would have carried the same decisions with less history.

## Removable without risk (verified)

| Item | Evidence | Status |
| --- | --- | --- |
| Review residue in `.git` (`candidate-views`, stale worktree metadata) | 9 view dirs, 10 worktree entries; all lineages burned | left to the review tooling; `git worktree prune` when stale |
| `known-bugs.md` past its 10-entry cap | 7 entries older than 30 days | archived to `known-bugs-archive.md` |
| Ignored artifacts (`reports/`, `logs/`, `.atl/`) | `.gitignore:45`, `:21`, `:59` | already ignored, nothing to do |

## Not cleanup: product or architecture decisions

| Item | Why it stays |
| --- | --- |
| ~~`server.js` (1167 lines, 0 importers)~~ | **Removed on 2026-12-08 by explicit decision**: it was a demo created to show a client, the bot never needed it, and the real backend is the FastAPI server. `server.js`, `package.json`, `package-lock.json` and the tracked README section are gone. |
| `config.py` (7-line shim) | Imported by **99 files** (`from config import` × 106 lines). Renaming is large mechanical churn with no behaviour gain. |
| 19 `default-false` flags | Read by the runtime (`TTF_REAL_ENABLED`, `CVD_FILTER_ENABLED`, `CORRELATION_RISK_ENABLED`, …). Removing them changes behaviour; enabling them needs validation evidence, not cleanup. |
| Genetic evolution batch/queue | In a live runtime path (`core/bot_app.py:346` → `core/bot_runtime.py:26`) even though it never fires. Removing it is a functional change with its own review. |
| `tools/` → `core/` imports (51 lines / 31 files) | Architecture refactor, not cleanup. |
| `optimal_threshold` column | Schema-only (`tools/learning.py:299`); tests assert retention. |

## Already gone (no action)

Root `learning.py`, `core/rag_cache.py` and their tests do not exist: the
`learning-prune` feature removed them.

## Rule for the next pass

Delete only what has zero importers **and** is not a documented feature. Anything
read by the runtime is a decision with a spec, a test and a review — not trash.
