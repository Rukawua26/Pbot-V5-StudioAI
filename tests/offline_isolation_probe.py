"""Executed only inside the runner's production sandbox manifest."""

import errno
import os
from pathlib import Path
import socket
import sys
import time


def main():
    mode, *args = sys.argv[1:]
    if mode == "streams":
        print("probe stdout", flush=True)
        print("probe stderr", file=sys.stderr, flush=True)
        return 7
    if mode == "descendant":
        print("descendant probe stderr", file=sys.stderr, flush=True)
        child = os.fork()
        if child == 0:
            os.setsid()  # Deliberately escape the launcher's original process group.
            print(f"descendant ready {os.readlink('/proc/self/ns/pid')}", flush=True)
            time.sleep(4)
            print("LATE DESCENDANT MARKER", flush=True)
            os._exit(0)
        os.waitpid(child, 0)
        return 0
    if mode == "sleep":
        print("before timeout stdout", flush=True)
        print("before timeout stderr", file=sys.stderr, flush=True)
        time.sleep(3)
        return 0

    canary, port, parent_netns = args
    assert os.readlink("/proc/self/ns/net") != parent_netns, "shared network namespace"
    for family, address in (
        (socket.AF_INET, ("127.0.0.1", int(port))),
        (socket.AF_INET6, ("::1", int(port))),
    ):
        try:
            with socket.socket(family) as connection:
                connection.settimeout(0.2)
                connection.connect(address)
        except OSError as exc:
            assert exc.errno in {
                errno.ENETUNREACH,
                errno.ECONNREFUSED,
                errno.EAFNOSUPPORT,
                errno.EADDRNOTAVAIL,
            }, f"unexpected network error: {exc.errno}"
        else:
            raise AssertionError("parent listener reachable")

    for path in (
        canary,
        "/proc/1/root" + canary,
        str(Path(canary).with_suffix(".py")),
        "/src/.env",
        "/src/config_hyperopt.json",
    ):
        try:
            with open(path, "rb"):
                raise AssertionError("unexposed file readable")
        except FileNotFoundError:
            continue
    for path in (
        "/src/config.py",
        "/outside-scratch",
        "/usr/offline-write-probe",
        "/venv/pyvenv.cfg",
        "/dev/shm/offline-write-probe",
    ):
        try:
            with open(path, "ab"):
                raise AssertionError("read-only path writable")
        except OSError as exc:
            assert exc.errno in {errno.EROFS, errno.EACCES}, (
                f"unexpected write error: {exc.errno}"
            )
    assert Path.cwd() == Path("/scratch/work")
    for variable in ("HOME", "TMPDIR", "XDG_RUNTIME_DIR", "SNIPER_PORTABLE_BASE_DIR"):
        directory = Path(os.environ[variable])
        assert directory.is_relative_to("/scratch")
        target = directory / "write-probe"
        target.write_text("scratch only")
        assert target.read_text() == "scratch only"
    for variable in (
        "BINANCE_API_KEY",
        "BINANCE_API_SECRET",
        "TELEGRAM_TOKEN",
        "PYTHONPATH",
        "PYTHONHOME",
        "OFFLINE_HOST_CANARY",
    ):
        assert variable not in os.environ, f"inherited {variable}"
    assert sys.prefix == "/venv", "not the real venv"
    assert sys.flags.isolated and sys.dont_write_bytecode
    from core.config.manager import Config

    assert Config.PAPER_MODE is True and Config.ALLOW_REAL_TRADING is False
    assert not Config.BINANCE_API_KEY and not Config.BINANCE_API_SECRET
    assert not Config.TELEGRAM_TOKEN and not Config.GITHUB_TOKEN
    print("isolation: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
