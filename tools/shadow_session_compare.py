"""Compare shadow-validation reports session by session.

Reads two or more JSON reports produced by

    tools/shadow_validation_report.py --json > reports/shadow_sesion_N.json

and prints one row per session with the trade economics, the delta against the
first session, and the per-regime split, so a PAPER+shadow campaign that runs
across several sessions (the bot's machine is not on 24/7) can be read without
opening the JSON by hand.

Pure stdlib, read-only, no config and no network: it only reshapes files that
already exist.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

METRICS = (
    "closed",
    "winrate_pct",
    "expectancy_pct",
    "expectancy_usd",
    "profit_factor",
    "total_pnl_usd",
    "fees_usd",
)
DELTA_METRICS = ("expectancy_pct", "expectancy_usd", "profit_factor", "total_pnl_usd")


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def find_trade_metrics(report: dict) -> dict:
    """Locate the trade metrics block, tolerating schema drift.

    The report nests them under a named key today; if that key is renamed the
    scan still finds the block by its required fields, so a schema change
    degrades to "found elsewhere" instead of silently comparing nothing.
    """
    for key in ("trades", "trade_metrics"):
        candidate = report.get(key)
        if isinstance(candidate, dict) and "expectancy_pct" in candidate:
            return candidate
    stack = [report]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if "winrate_pct" in node and "expectancy_pct" in node:
                return node
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return {}


def session_label(report: dict, path: Path) -> str:
    selection = report.get("selection")
    if isinstance(selection, dict):
        start = str(selection.get("start") or "")[:10]
        if start:
            return start
    return path.stem


def summarize(report: dict, path: Path) -> dict:
    metrics = find_trade_metrics(report)
    row = {"session": session_label(report, path), "source": path.name}
    for name in METRICS:
        row[name] = _number(metrics.get(name))
    regimes = metrics.get("by_regime")
    row["by_regime"] = dict(regimes) if isinstance(regimes, dict) else {}
    return row


def add_deltas(rows: list[dict]) -> list[dict]:
    """Delta of each session against the first one (None when not comparable)."""
    if not rows:
        return rows
    base = rows[0]
    for row in rows[1:]:
        for name in DELTA_METRICS:
            current, origin = row.get(name), base.get(name)
            row[f"delta_{name}"] = (
                round(current - origin, 4)
                if current is not None and origin is not None
                else None
            )
    return rows


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def render(rows: list[dict]) -> str:
    header = (
        f"{'sesión':<12} {'trades':>6} {'win%':>6} {'exp%':>7} {'exp$':>7} "
        f"{'PF':>6} {'pnl$':>8} {'fees$':>7} {'d_exp$':>7} {'regímenes':<24}"
    )
    lines = [header, "-" * len(header)]
    for row in rows:
        regimes = ", ".join(
            f"{name}:{count}"
            for name, count in sorted(row.get("by_regime", {}).items())
        )
        lines.append(
            f"{row['session']:<12} {_fmt(row.get('closed')):>6} "
            f"{_fmt(row.get('winrate_pct')):>6} {_fmt(row.get('expectancy_pct')):>7} "
            f"{_fmt(row.get('expectancy_usd')):>7} {_fmt(row.get('profit_factor')):>6} "
            f"{_fmt(row.get('total_pnl_usd')):>8} {_fmt(row.get('fees_usd')):>7} "
            f"{_fmt(row.get('delta_expectancy_usd')):>7} {regimes[:24]:<24}"
        )
    return "\n".join(lines)


def load(paths: list[Path]) -> list[dict]:
    rows = []
    for path in paths:
        try:
            report = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError) as error:
            raise SystemExit(f"shadow_session_compare: {path}: {error}") from error
        if not isinstance(report, dict):
            raise SystemExit(f"shadow_session_compare: {path}: not a report object")
        rows.append(summarize(report, path))
    return add_deltas(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    rows = load(args.reports)
    if args.as_json:
        print(json.dumps(rows, indent=2, sort_keys=True))
    else:
        print(render(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
