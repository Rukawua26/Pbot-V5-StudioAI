#!/usr/bin/env python3
"""Stdlib-only host launcher. Never import application or venv code on the host."""

import argparse
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
# Only indexed direct .py children of these known public packages are eligible.
SOURCE_DIRS = (
    "core",
    "core/analytics",
    "core/commands",
    "core/config",
    "core/providers",
    "core/risk",
    "core/signals",
    "core/signals/mtf",
    "core/strategy",
    "core/strategy/agents",
    "core/strategy/triple_tf",
    "tools",
    "tools/intelligence",
    "tests",
    "tests/mocks",
)
TASK_SOURCES = (
    "tests/offline_isolation_probe.py",
    "tests/test_offline_isolated_runner.py",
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


def reject(message):
    raise ValueError(message)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        reject(message)


def arguments():
    parser = Parser(add_help=False, allow_abbrev=False)
    parser.add_argument("--timeout", default="30")
    parser.add_argument("--probe")
    for option in ("canary", "port", "parent-netns"):
        parser.add_argument("--" + option)
    parser.add_argument("tests", nargs="*")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9]+", args.timeout) or not 1 <= int(args.timeout) <= 600:
        reject("timeout must be an integer in 1..600 seconds")
    args.timeout = int(args.timeout)
    if args.probe and args.probe not in (
        "containment",
        "streams",
        "sleep",
        "descendant",
    ):
        reject("unsupported probe")
    if (bool(args.probe) == bool(args.tests)) or len(args.tests) > 16:
        reject("select 1..16 unittest classes/methods or one probe")
    if args.probe == "containment":
        if not (
            args.canary
            and Path(args.canary).is_absolute()
            and args.port
            and args.port.isdecimal()
            and 1 <= int(args.port) <= 65535
            and args.parent_netns
            and re.fullmatch(r"net:\[[0-9]+\]", args.parent_netns)
        ):
            reject("containment requires synthetic --canary, --port and --parent-netns")
    elif any((args.canary, args.port, args.parent_netns)):
        reject("probe arguments require containment mode")
    for selection in args.tests:
        if not re.fullmatch(
            r"tests\.test_[A-Za-z0-9_]+\.[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)?",
            selection,
        ):
            reject(f"invalid unittest selection: {selection}")
    return args


def ordinary(path, directory=False):
    """Reject symlinked mount roots/ancestors and special files before binding."""
    if path.resolve(strict=True) != path or not (
        path.is_dir() if directory else stat.S_ISREG(path.stat().st_mode)
    ):
        reject(f"unsupported installation/source path: {path}")
    return path


def audit_installation(path):
    # Do not follow links or read package code. Unsupported links fail closed.
    for directory, dirs, files in os.walk(path, followlinks=False, onerror=reject):
        for name in dirs + files:
            entry = Path(directory) / name
            if entry.is_symlink() or not (entry.is_dir() or entry.is_file()):
                reject(f"unsupported dependency entry: {entry}")
        for name in files:
            if name.endswith(".pth"):
                entry = Path(directory) / name
                for line in entry.read_text().splitlines():
                    # Executable .pth hooks run only INSIDE the sandbox. External
                    # path additions are unsupported; never mount their targets.
                    if line and not line.startswith(("#", "import ", "import\t")):
                        target = (entry.parent / line).resolve()
                        if not target.is_relative_to(path):
                            reject(f"unsupported dependency path in: {entry}")


def source_mounts(selections):
    gitdir = ordinary(ROOT / ".git", directory=True)
    patterns = [f":(top,glob){directory}/*.py" for directory in SOURCE_DIRS]
    try:
        result = subprocess.run(
            [
                "/usr/bin/git",
                "--no-optional-locks",
                "-c",
                "core.fsmonitor=false",
                "--git-dir=" + str(gitdir),
                "--work-tree=" + str(ROOT),
                "ls-files",
                "--cached",
                "-z",
                "--",
                "config.py",
                "main.py",
                *patterns,
            ],
            env={"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=5,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        reject("cannot read repository Git index; no source fallback")
    sources = set(TASK_SOURCES)
    for raw in result.stdout.split(b"\0"):
        if not raw:
            continue
        relative = Path(os.fsdecode(raw))
        # El indice puede listar un archivo del worktree que ya no existe: un
        # borrado sin stage es un estado normal antes de commitear, y no hay
        # nada que montar. Sin este salto el runner muere con ENOENT.
        if not (ROOT / relative).is_file():
            continue
        if (
            str(relative.parent) in SOURCE_DIRS
            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*\.py", relative.name)
            or str(relative) in ("config.py", "main.py")
        ):
            sources.add(str(relative))
    for selection in selections:
        module = ".".join(selection.split(".")[:2])
        if module.replace(".", "/") + ".py" not in sources:
            reject(f"unexposed unittest module: {module}")
    return [(ordinary(ROOT / name), "/src/" + name) for name in sorted(sources)]


def manifest(selections):
    if not Path("/usr/bin/bwrap").is_file():
        reject("bubblewrap unavailable; no host fallback")
    cfg = ordinary(ROOT / ".venv/pyvenv.cfg")
    settings = dict(
        line.split(" = ", 1) for line in cfg.read_text().splitlines() if " = " in line
    )
    if settings.get("include-system-site-packages") != "false":
        reject("venv must disable system site-packages")
    version = settings.get("version", "")
    if not re.fullmatch(r"3\.12\.[0-9]+", version):
        reject("unsupported venv version (requires 3.12)")
    executable = (ROOT / ".venv/bin/python").resolve(strict=True)
    native = ordinary(Path(settings.get("executable", "")))
    if executable != native or native.name != "python3.12":
        reject("venv interpreter does not match recorded native executable")
    prefix = native.parent.parent
    stdlib = ordinary(prefix / "lib/python3.12", directory=True)
    packages = ordinary(ROOT / ".venv/lib/python3.12/site-packages", directory=True)
    # This layout is deliberately bounded, not an auto-discovery of host paths.
    home = Path(settings.get("home", ""))
    if not home.is_absolute() or (home / "python3.12").resolve(strict=True) != native:
        reject("unsupported pyvenv home")
    mounts = [
        (cfg, "/venv/pyvenv.cfg"),
        (native, "/venv/bin/python"),
        (native, str(native)),
        (native, str(home / "python3.12")),
        (packages, "/venv/lib/python3.12/site-packages"),
    ]
    audit_installation(packages)
    for child in sorted(stdlib.iterdir()):
        if child.name in ("site-packages", "__pycache__"):
            continue
        ordinary(child, directory=child.is_dir())
        if child.is_dir():
            audit_installation(child)
        mounts.append((child, str(child)))
    return mounts + source_mounts(selections)


def main():
    if sys.argv[1:] in (["--help"], ["-h"]):
        print(HELP, end="")
        return 0
    args = arguments()
    mounts = manifest(args.tests)
    command = [
        "/usr/bin/bwrap",
        "--unshare-user",
        "--unshare-pid",
        "--unshare-net",
        "--unshare-ipc",
        "--unshare-uts",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--clearenv",
    ]
    for path in ("/usr", "/lib", "/lib64"):
        if not Path(path).exists():
            reject(f"unsupported system installation: {path}")
        command += ["--ro-bind", path, path]
    for source, destination in mounts:
        command += ["--ro-bind", str(source), destination]
    command += [
        "--proc",
        "/proc",
        "--remount-ro",
        "/proc",
        "--dev",
        "/dev",
        "--remount-ro",
        "/dev",
        "--tmpfs",
        "/scratch",
    ]
    environment = {
        "PATH": "/venv/bin:/usr/bin",
        "HOME": "/scratch/home",
        "TMPDIR": "/scratch/tmp",
        "XDG_RUNTIME_DIR": "/scratch/run",
        "SNIPER_PORTABLE_BASE_DIR": "/scratch/runtime",
        "SNIPER_DISABLE_FILE_TELEMETRY": "1",
        "LANG": "C.UTF-8",
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
    }
    for directory in ("work", "home", "tmp", "run", "runtime"):
        command += ["--dir", "/scratch/" + directory]
    for key, value in environment.items():
        command += ["--setenv", key, value]
    command += ["--chdir", "/scratch/work", "--remount-ro", "/"]
    bootstrap = "import sys,runpy; sys.path.insert(0,'/src'); "
    if args.probe:
        bootstrap += "runpy.run_path('/src/tests/offline_isolation_probe.py',run_name='__main__')"
        targets = [args.probe]
        if args.probe == "containment":
            targets += [args.canary, args.port, args.parent_netns]
    else:
        bootstrap += "sys.argv=['unittest','-v',*sys.argv[1:]]; runpy.run_module('unittest',run_name='__main__')"
        targets = args.tests
    command += ["/venv/bin/python", "-I", "-B", "-c", bootstrap, *targets]
    # No buffering/rewriting of child stdout/stderr; no inherited stdin or extra FDs.
    with subprocess.Popen(
        command, env={}, stdin=subprocess.DEVNULL, start_new_session=True
    ) as process:
        try:
            result = process.wait(timeout=args.timeout)
            return result if result >= 0 else 128 - result
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            print(
                f"offline runner: timeout after {args.timeout} seconds", file=sys.stderr
            )
            return 124


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError) as exc:
        print(f"offline runner: {exc}", file=sys.stderr)
        raise SystemExit(2)
