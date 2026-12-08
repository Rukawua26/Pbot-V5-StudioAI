# Offline isolated tests (Linux)

Use `scripts/run_offline_isolated.py` before importing application configuration in
local tests. The **host launcher uses only system Python's stdlib**; application,
venv imports and executable `.pth` hooks run only after bubblewrap isolation.
Do not invoke the launcher with an unisolated venv interpreter: Python startup
would process that venv's `.pth` hooks before the launcher can protect it.

```bash
/usr/bin/python3 -I -B scripts/run_offline_isolated.py --help
/usr/bin/python3 -I -B tests/test_offline_isolated_runner.py
```

The second command uses synthetic canaries in system temporary directories (removed
by test teardown), not genuine private files. It checks the **same manifest** used
for unittest execution: an external canary and Python fixture are unreadable,
including through the sandbox PID 1 root; network namespace differs and the parent's
proven-reachable loopback listener is unreachable; sources, dependencies and root
reject writes; scratch directories accept writes; inherited synthetic credentials
are absent; real `Config` imports with PAPER defaults and no credentials. Separate
probes assert exact child streams/exit status, timeout output, and fail-closed CLI,
unsupported venv, symlink and external `.pth` path rejection. A synthetic empty-index
repository proves untracked private-named Python fixtures are excluded and unchanged,
excluded test selections fail before startup, and symlinked source ancestors fail
closed. The descendant probe forks a session-detached child that attempts a delayed
output marker: exact timeout streams exclude it, and a host pidfd for that known
child is readable (exited) immediately after launcher exit. Only this launcher's
own process-tree namespace/children metadata is inspected, never unrelated processes.
These checks use no genuine private material and have no skipped checks.

## Bounded application smoke (integration)

Run these only after containment tests pass. They exercise existing PAPER/SHADOW
wallet/reconciliation behavior and SHADOW sizing, not T1/T11 independent proofs:

```bash
/usr/bin/python3 -I -B scripts/run_offline_isolated.py --timeout 120 tests.test_shadow_wallet_runtime.ShadowWalletRuntimeTest.test_wallet_sync_skips_exchange_positions_in_paper tests.test_reconciliation.ReconciliationTest.test_paper_bootstrap_reconciliation_skips_exchange_and_restores_margin tests.test_risk_position_sizing.RiskPositionSizingTest.test_shadow_size_allows_min_notional_despite_real_risk_cap
```

Selections must be `tests.test_MODULE.Class[.method]`, at most 16. There is no
arbitrary command, discovery, environment forwarding, system-interpreter fallback
or full-suite default. This runner does not authorize REAL, T6, blocked proof retries
or any other activity. Passing containment is not a trading correctness proof.
Read-only `/dev/shm` can make joblib warn and fall back to serial execution. A passing
smoke is not parallelism evidence; do not weaken mounts to suppress that warning.

## Boundary and supported installation

- Requires `/usr/bin/bwrap`, working Linux user/PID/network/IPC/UTS namespaces,
  and the repository's real Python 3.12 venv with system-site-packages disabled.
  The native executable must match `pyvenv.cfg`; its exact target, stdlib and
  configured interpreter home alias are resolved without executing venv Python.
- Only **Git-indexed** direct regular `.py` children of the launcher's explicit
  `SOURCE_DIRS` package list, plus indexed root `config.py` and `main.py`, appear
  read-only under `/src`. The only untracked exceptions are this task's exact
  `tests/offline_isolation_probe.py` and `tests/test_offline_isolated_runner.py`.
  The host invokes `/usr/bin/git ls-files --cached` with constrained pathspecs,
  cleaned environment, global/system config disabled, fsmonitor disabled and no
  optional locks; it does not inventory the whole tree or execute source code.
  Indexed files in these public packages are assumed intentionally public. New T2
  source must be deliberately staged by its authorized owner before use; the runner
  never stages or otherwise mutates Git. Unexposed test modules are rejected before
  sandbox startup. Any selected source symlink or symlink ancestor fails closed.
  No broad repository/home bind followed by masking; no host config, hyperopt JSON,
  datasets, DB, logs, models, hidden files or cache mounts. Missing hyperopt uses
  real defaults.
- Public `/usr`, `/lib`, `/lib64`, the native stdlib (excluding native site-packages)
  and venv site-packages are read-only. Installation symlinks/special entries and
  `.pth` path additions outside their audited installation subtree are unsupported.
  `.pth` import hooks execute inside confinement, never in the host launcher.
  These system directories are assumed to contain installed public software: this
  is **not** a sandbox for private files installed inside `/usr`, `/lib`, `/lib64`
  or the mounted Python installation paths. No actual private files are inspected
  to establish that assumption.
- Root, `/proc` (local PID namespace) and synthetic `/dev` are read-only. Only
  `/scratch` is a writable filesystem, with ephemeral work/home/temp/runtime dirs.
  Standard device I/O such as `/dev/null` remains available. Host `/tmp`, `/run`,
  `/etc` and private home contents are not mounted. Dropped capabilities, a new
  session, no stdin/extra inherited descriptors and die-with-parent limit escape
  through parent processes. Inherited stdout/stderr are intentional output channels.
- The environment is rebuilt from literals: portable runtime/scratch paths,
  telemetry disabled, UTF-8 locale and one BLAS/OMP thread. `-I -B` disables user
  Python environment/site paths and bytecode writes; `/src` is inserted explicitly.
- `--timeout` is an integer 1..600 (default 30): the sandbox wall-clock budget starts
  after host manifest validation. Expiry kills/waits for bubblewrap's process group
  (PID-namespace children die with it), preserves already-emitted output, appends
  `offline runner: timeout after N seconds` to stderr and exits 124. Normal child
  stdout/stderr pass through unchanged; exits are preserved (signals map to 128+N).
  CLI/preflight errors exit 2; bubblewrap setup errors propagate, with no fallback.

This is a filesystem/network boundary for trusted local tests and public installed
packages, not a defense against a compromised kernel/bubblewrap, malicious concurrent
host mount-source replacement, or CPU/memory exhaustion. Dependencies requiring
unmounted native libraries or external editable installs fail rather than expanding
mounts automatically. Do not weaken the manifest to make an unrelated test pass.

## Hosted CI

`tests/test_offline_isolated_runner.py` needs bubblewrap and a project `.venv` whose
interpreter the bounded layout can mount. A hosted CI runner provides neither and its
toolcache interpreter needs native libraries outside the mounts, so the runner refuses
(exit 127) — by design, not by regression. Those tests therefore skip there with an
explicit reason and keep running on a workstation that meets the contract. Do not add a
host fallback or a wider manifest to make them pass in CI.
