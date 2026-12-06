# Agent Context

Project root: `/home/miguel/Pbot-V5-StudioAI`.

Files in this folder:

- `summaries/architecture.md` - short, hand-maintained navigation notes (entry points and key modules).
- `snapshots/latest-runtime.json` - placeholder from the original `agent-context-kit` run (`"status": "static-index"`, no runtime state). Its `root` and timestamp are historical; do not treat it as live state.

Removed: the project-level structure map (`repo-map.json`). Its generator, `agent-context-kit`, is not installed and the map had gone stale (old root path, deleted modules). It remains recoverable from git history.

For a machine-level index, use `~/docs/agent-context/repo-map.json`, queried with `python3 ~/tools/agent_context/query_context.py`.
