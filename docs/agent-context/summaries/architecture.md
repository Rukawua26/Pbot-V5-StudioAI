# Architecture Notes

- Root: `/home/miguel/Pbot-V5-StudioAI`
- Hand-maintained; no file or symbol counts are kept here because they go stale. For structure, use `git ls-files` or the machine-level index (see `../README.md`).
- Authoritative sources: `AGENTS.md` and `docs/engineering/memoria-tecnica.md`.

## Key files
- `main.py` - minimal entry point; loads the environment and calls `run_entrypoint` from `core/bot_app.py`
- `core/bot_app.py` - builds `Bot` and wires runtime, loops, dashboard, Telegram, wallet sync
- `core/execution_service.py` - order execution service
- `core/execution_adapters.py` - execution adapters, including `shadow_live`
- `tools/learning.py` - `Brain` used at runtime
- `tests/` - unit tests (`test_*.py`)
