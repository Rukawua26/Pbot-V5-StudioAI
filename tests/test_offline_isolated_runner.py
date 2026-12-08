"""Host-side stdlib tests; run this file directly with system Python -I -B."""

import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "scripts/run_offline_isolated.py"
# The runner deliberately refuses to run without bubblewrap and a project venv
# whose interpreter it can mount. Where the host cannot satisfy that contract
# (e.g. a hosted CI runner whose toolcache interpreter needs libraries outside
# the bounded layout) the honest outcome is an explicit skip, not a weakened
# sandbox: these tests still run on a workstation that meets the contract.
CONTAINMENT_UNAVAILABLE = (
    None
    if Path("/usr/bin/bwrap").is_file() and (ROOT / ".venv/pyvenv.cfg").is_file()
    else (
        "offline containment needs bubblewrap and a project .venv whose "
        "interpreter is mountable; not available on this host"
    )
)
HELP = """usage: run_offline_isolated.py [--timeout SECONDS] TEST [TEST ...]

Run bounded unittest class/method selections offline in bubblewrap.
Only public Python sources and read-only runtime installations are exposed.

options:
  -h, --help         show this help message and exit
  --timeout SECONDS  wall-clock limit (1..600, default 30); expiry exits 124
  --probe MODE      containment, streams, sleep, or descendant (same sandbox)
  --canary PATH     synthetic external canary for containment probe
  --port PORT       parent loopback listener port for containment probe
  --parent-netns NS  parent network namespace link for containment probe

TEST must be tests.test_MODULE.Class[.method]; at most 16 selections.
No discovery, arbitrary commands, environment forwarding, or host fallback.
"""


@unittest.skipIf(CONTAINMENT_UNAVAILABLE, CONTAINMENT_UNAVAILABLE or "")
class OfflineRunnerTest(unittest.TestCase):
    def invoke(self, *args, runner=RUNNER):
        return subprocess.run(
            [sys.executable, "-I", "-B", str(runner), *args],
            capture_output=True,
            text=True,
            timeout=15,
            env={
                "PATH": "/usr/bin:/bin",
                "BINANCE_API_KEY": "synthetic-key",
                "BINANCE_API_SECRET": "synthetic-secret",
                "TELEGRAM_TOKEN": "synthetic-token",
                "OFFLINE_HOST_CANARY": "synthetic-env",
                "PYTHONPATH": "/unexposed",
            },
        )

    def test_help(self):
        result = self.invoke("--help")
        self.assertEqual(
            (result.returncode, result.stdout, result.stderr), (0, HELP, "")
        )

    def test_rejected_inputs(self):
        cases = [
            ([], "select 1..16 unittest classes/methods or one probe"),
            (["discover"], "invalid unittest selection: discover"),
            (
                ["tests.test_risk_position_sizing"],
                "invalid unittest selection: tests.test_risk_position_sizing",
            ),
            (
                ["--timeout", "0", "tests.test_x.C"],
                "timeout must be an integer in 1..600 seconds",
            ),
            (
                ["--timeout", "nan", "tests.test_x.C"],
                "timeout must be an integer in 1..600 seconds",
            ),
            (["--probe", "unknown"], "unsupported probe"),
            (
                ["--probe", "containment"],
                "containment requires synthetic --canary, --port and --parent-netns",
            ),
            (
                ["--probe", "streams", "tests.test_x.C"],
                "select 1..16 unittest classes/methods or one probe",
            ),
            (
                ["--canary", "/tmp/synthetic", "tests.test_x.C"],
                "probe arguments require containment mode",
            ),
            (
                ["tests.test_x.C"] * 17,
                "select 1..16 unittest classes/methods or one probe",
            ),
        ]
        for args, message in cases:
            with self.subTest(args=args):
                result = self.invoke(*args)
                self.assertEqual(
                    (result.returncode, result.stdout, result.stderr),
                    (2, "", f"offline runner: {message}\n"),
                )

    def test_containment_and_real_config(self):
        with tempfile.TemporaryDirectory(prefix="offline-canary-") as directory:
            canary = Path(directory) / "external.env"
            source = canary.with_suffix(".py")
            canary.write_text("synthetic-private-canary")
            source.write_text("raise RuntimeError('must not be exposed')\n")
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen()
                port = listener.getsockname()[1]
                # Establish that the parent endpoint really is reachable before isolation.
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    accepted, _ = listener.accept()
                    accepted.close()
                result = self.invoke(
                    "--probe",
                    "containment",
                    "--canary",
                    str(canary),
                    "--port",
                    str(port),
                    "--parent-netns",
                    os.readlink("/proc/self/ns/net"),
                )
            self.assertEqual(
                (result.returncode, result.stdout, result.stderr),
                (0, "isolation: ok\n", ""),
            )
            self.assertEqual(canary.read_text(), "synthetic-private-canary")
            self.assertEqual(
                source.read_text(), "raise RuntimeError('must not be exposed')\n"
            )

    def test_preserves_child_streams_and_exit(self):
        result = self.invoke("--probe", "streams")
        self.assertEqual(
            (result.returncode, result.stdout, result.stderr),
            (7, "probe stdout\n", "probe stderr\n"),
        )

    def test_timeout_is_explicit(self):
        result = self.invoke("--timeout", "1", "--probe", "sleep")
        self.assertEqual(
            (result.returncode, result.stdout, result.stderr),
            (
                124,
                "before timeout stdout\n",
                "before timeout stderr\noffline runner: timeout after 1 seconds\n",
            ),
        )

    def test_untracked_sources_are_not_exposed(self):
        with tempfile.TemporaryDirectory(prefix="offline-index-") as directory:
            root = Path(directory)
            runner = root / "scripts/run_offline_isolated.py"
            runner.parent.mkdir()
            runner.write_text(RUNNER.read_text())
            # No staging/commits: an empty synthetic repository plus the two
            # explicit task-source exceptions is enough to test exclusion.
            subprocess.run(
                ["/usr/bin/git", "init", "--quiet", "--template=", str(root)],
                env={"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=True,
                timeout=3,
            )
            for name in (
                "core core/analytics core/commands core/config core/providers "
                "core/risk core/signals core/signals/mtf core/strategy "
                "core/strategy/agents core/strategy/triple_tf tools "
                "tools/intelligence tests tests/mocks"
            ).split():
                (root / name).mkdir(parents=True, exist_ok=True)
            venv = root / ".venv"
            (venv / "bin").mkdir(parents=True)
            (venv / "pyvenv.cfg").write_text((ROOT / ".venv/pyvenv.cfg").read_text())
            (venv / "bin/python").symlink_to((ROOT / ".venv/bin/python").resolve())
            (venv / "lib/python3.12/site-packages").mkdir(parents=True)
            fixtures = [
                "core/private_fixture.py",
                "tools/private_fixture.py",
                "tests/test_private_fixture.py",
                "config.py",
                "main.py",
            ]
            for name in fixtures:
                (root / name).write_text("# synthetic private source canary\n")
            (root / "tests/offline_isolation_probe.py").write_text(
                (ROOT / "tests/offline_isolation_probe.py").read_text()
            )
            public_test = root / "tests/test_offline_isolated_runner.py"
            public_test.write_text(
                "from pathlib import Path\nimport unittest\n"
                "class PublicFixture(unittest.TestCase):\n"
                " def test_untracked(self):\n"
                f"  for name in {fixtures!r}:\n"
                "   self.assertFalse(Path('/src', name).exists(), 'untracked source exposed')\n"
            )
            before = {name: (root / name).read_bytes() for name in fixtures}
            self.assertTrue(
                all(
                    value == b"# synthetic private source canary\n"
                    for value in before.values()
                )
            )
            result = self.invoke(
                "tests.test_offline_isolated_runner.PublicFixture.test_untracked",
                runner=runner,
            )
            self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
            self.assertRegex(
                result.stderr,
                r"\Atest_untracked \(tests\.test_offline_isolated_runner\.PublicFixture\.test_untracked\) \.\.\. ok\n\n-+\nRan 1 test in [0-9.]+s\n\nOK\n\Z",
            )
            result = self.invoke(
                "tests.test_private_fixture.PrivateFixture.test_private", runner=runner
            )
            self.assertEqual(
                (result.returncode, result.stdout, result.stderr),
                (
                    2,
                    "",
                    "offline runner: unexposed unittest module: tests.test_private_fixture\n",
                ),
            )
            (root / "tests").rename(root / "public-fixtures")
            (root / "tests").symlink_to(
                root / "public-fixtures", target_is_directory=True
            )
            result = self.invoke(
                "tests.test_offline_isolated_runner.PublicFixture.test_untracked",
                runner=runner,
            )
            self.assertEqual(
                (result.returncode, result.stdout, result.stderr),
                (
                    2,
                    "",
                    f"offline runner: unsupported installation/source path: {root / 'tests/offline_isolation_probe.py'}\n",
                ),
            )
            self.assertEqual(
                {name: (root / name).read_bytes() for name in fixtures}, before
            )

    def test_timeout_reaps_detached_descendant(self):
        command = [
            sys.executable,
            "-I",
            "-B",
            str(RUNNER),
            "--timeout",
            "2",
            "--probe",
            "descendant",
        ]
        with subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={},
        ) as process:
            ready, _, _ = select.select([process.stdout], [], [], 6)
            self.assertTrue(ready, "probe did not become ready")
            line = process.stdout.readline()
            self.assertRegex(line, r"\Adescendant ready pid:\[[0-9]+\]\n\Z")
            # Only metadata of this launcher's own descendants, never a /proc scan.
            pending = [process.pid]
            leaves = []
            while pending:
                pid = pending.pop()
                children = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
                pending.extend(map(int, children))
                if not children and pid != process.pid:
                    leaves.append(pid)
            self.assertEqual(len(leaves), 1)
            leaf = leaves[0]
            self.assertEqual(
                line, f"descendant ready {os.readlink(f'/proc/{leaf}/ns/pid')}\n"
            )
            descriptor = os.pidfd_open(leaf)
            try:
                self.assertEqual(select.select([descriptor], [], [], 0)[0], [])
                process.wait(timeout=6)
                self.assertEqual(
                    select.select([descriptor], [], [], 0)[0],
                    [descriptor],
                    "detached child still alive after launcher exit",
                )
                stdout, stderr = process.communicate(timeout=1)
                self.assertEqual(
                    (process.returncode, line + stdout, stderr),
                    (
                        124,
                        line,
                        "descendant probe stderr\noffline runner: timeout after 2 seconds\n",
                    ),
                )
                # EOF plus a readable pidfd prove the detached child is dead,
                # not merely silent or still waiting to emit its delayed marker.
                self.assertEqual(
                    select.select([descriptor], [], [], 0)[0], [descriptor]
                )
            finally:
                os.close(descriptor)

    def test_unsupported_installations_fail_without_fallback(self):
        with tempfile.TemporaryDirectory(prefix="offline-layout-") as directory:
            root = Path(directory)
            runner = root / "scripts/run_offline_isolated.py"
            runner.parent.mkdir()
            runner.write_text(RUNNER.read_text())
            venv = root / ".venv"
            venv.mkdir()
            cfg = venv / "pyvenv.cfg"
            cfg.write_text("include-system-site-packages = false\nversion = 3.99.0\n")
            result = self.invoke("--probe", "streams", runner=runner)
            self.assertEqual(
                (result.returncode, result.stdout, result.stderr),
                (2, "", "offline runner: unsupported venv version (requires 3.12)\n"),
            )
            cfg.write_text((ROOT / ".venv/pyvenv.cfg").read_text())
            (venv / "bin").mkdir()
            (venv / "bin/python").symlink_to((ROOT / ".venv/bin/python").resolve())
            packages = venv / "lib/python3.12/site-packages"
            packages.mkdir(parents=True)
            injection = packages / "external.pth"
            injection.write_text("../../outside\n")
            result = self.invoke("--probe", "streams", runner=runner)
            self.assertEqual(
                (result.returncode, result.stdout, result.stderr),
                (
                    2,
                    "",
                    f"offline runner: unsupported dependency path in: {injection}\n",
                ),
            )
            injection.write_text("# no external additions\n")
            link = packages / "external-link"
            link.symlink_to("/usr/lib")
            result = self.invoke("--probe", "streams", runner=runner)
            self.assertEqual(
                (result.returncode, result.stdout, result.stderr),
                (2, "", f"offline runner: unsupported dependency entry: {link}\n"),
            )
            self.assertEqual(injection.read_text(), "# no external additions\n")
            self.assertEqual(os.readlink(link), "/usr/lib")


if __name__ == "__main__":
    unittest.main()


def _runner_module():
    """Load the runner as a module; its main() is guarded so import is inert."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("pbot_offline_runner", RUNNER)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class SourceMountsTests(unittest.TestCase):
    """An index entry with no file in the worktree is skipped, never fatal."""

    def test_tracked_file_missing_from_the_worktree_is_skipped(self):
        from unittest import mock

        runner = _runner_module()
        listing = b"core/__deleted_probe__.py\0core/trade_helpers.py\0"
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=listing, stderr=b""
        )
        with mock.patch.object(runner.subprocess, "run", return_value=completed):
            mounts = runner.source_mounts([])
        destinations = [destination for _, destination in mounts]
        self.assertNotIn("/src/core/__deleted_probe__.py", destinations)
        self.assertIsInstance(mounts, list)
