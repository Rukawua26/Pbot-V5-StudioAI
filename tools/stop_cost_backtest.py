#!/usr/bin/env python3
"""Frozen OFFLINE/read-only TTF stop/cost experiment (prereg-stop-cost.md).

Usage: python -m tools.stop_cost_backtest --split explore [--json]
       python -m tools.stop_cost_backtest --split validate [--json]
       Add --workers N for per-symbol processes (default 1; at most 4 recommended).

Reads only complete cached months, never downloads or writes state. All eight
symbols are required for verdicts. Holdout requires --confirm-holdout, a Validate
survivor and an explicit single-use human decision; no receipt is persisted.

Conservative interpretations, fixed before results:
* Use repository TTF defaults, not local environment/runtime configuration.
  Indicators restart within each registered split; no outside warm-up is read.
* Entry means adverse slipped fill, as in TTF/hypothesis_backtest. Effective R
  and the hard-stop percentage use that entry. Structural TP is NOT recomputed.
* Preserve TTF signals, setup reservation, session filter, gap/SL-first and
  trailing exits. Each variant has its own single-position book. Pair A2/A1 by
  (symbol, side, signal_time, entry_time), only at common accepted events; report
  unmatched counts. A paired comparison is information, not a promotion gate.
* Raw prices determine gross; adverse slippage is charged on BOTH sides including
  TP, as registered. Fees use slipped entry + exit fills, matching the other tool.
* Reuse the IID 10,000-draw seeded bootstrap, with a local quantile hook for the
  99.17% lower bound (lower tail 0.0083); gates use unrounded values. Same sign
  means nonzero expectancy sign; Explore alone is diagnostic. Validate eligibility
  is not promotion: Holdout must still pass once. A Validate A0 gross failure
  vetoes all; the gross-edge gate is not reapplied on Holdout.
* Universe completeness refers to loaded/selected symbols, even with no trades.
  Validate output includes the Explore report used for its sign comparison.

The reused functions lack injection hooks. Local function bindings supply exit
and quantile hooks without monkeypatching their modules or changing their code.
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass, replace
from multiprocessing import get_context
from types import FunctionType, SimpleNamespace

import numpy as np
import pandas as pd

from tools import hypothesis_backtest as hb
from tools import ttf_backtest as ttf

VARIANTS = {"A0": None, "A1": 0.005, "A2": 0.01}


@dataclass
class OfflineParams(ttf.TTFBacktestParams):
    """TTF's checked-in defaults, without its runtime-config import factories."""

    min_rrr: float = 1.8
    entry_penalty_slippage: float = 0.001
    max_entry_sl_pct: float = 3.0
    session_filter: bool = True

    def signal_params(self):
        return ttf.TTFSignalParams()


def _bind(function, **hooks):
    """Bind existing function code to local hooks; never mutate shared globals."""
    return FunctionType(
        function.__code__,
        {**function.__globals__, **hooks},
        function.__name__,
        function.__defaults__,
        function.__closure__,
    )


def bootstrap_lower(values: np.ndarray, tail: float = 0.025) -> float | None:
    """Reuse hypothesis bootstrap draws/seed/batching, only injecting the tail."""
    array_api = SimpleNamespace(
        random=np.random,
        empty=np.empty,
        quantile=lambda means, _: np.quantile(means, tail),
    )
    return _bind(hb.bootstrap_lower, np=array_api)(values)


def backtest_symbol(symbol: str, candles: pd.DataFrame, variants=None) -> dict:
    """Run unchanged TTF signal/entry books with locally wrapped exit simulation."""
    params = OfflineParams(fee_rate=hb.FEE, slippage_pct=hb.SLIPPAGE)
    books = {}
    for variant in VARIANTS if variants is None else variants:
        hard_pct = VARIANTS[variant]
        measurements = []

        def exit_hook(
            side, entry_idx, entry, sl, tp, o, high, low, close, params, frame
        ):
            direction = 1 if side == "BUY" else -1
            if hard_pct is not None:
                hard = entry * (1 - direction * hard_pct)
                sl = max(sl, hard) if direction == 1 else min(sl, hard)
            risk = abs(entry - sl)
            # Zero exit slippage exposes raw exit prices; all exit logic is reused.
            result = ttf._simulate_exit(
                side,
                entry_idx,
                entry,
                sl,
                tp,
                o,
                high,
                low,
                close,
                replace(params, slippage_pct=0.0),
                frame,
            )
            idx, raw_exit, reason, mfe, mae = result
            fill = raw_exit * (1 - direction * hb.SLIPPAGE)
            raw_entry = float(o[entry_idx])
            gross = direction * (raw_exit - raw_entry) / risk
            cost = (
                hb.FEE * (entry + fill)
                + direction * (entry - raw_entry + raw_exit - fill)
            ) / risk
            measurements.append((sl, risk / entry * 100, gross, cost))
            return idx, fill, reason, mfe, mae

        run = _bind(ttf.backtest_symbol, _simulate_exit=exit_hook)
        trades = run(symbol, candles, params)
        books[variant] = [
            replace(
                trade,
                stop_loss=sl,
                risk_pct=risk_pct,
                gross_r=gross,
                cost_r=cost,
                net_r=gross - cost,
            )
            for trade, (sl, risk_pct, gross, cost) in zip(trades, measurements)
        ]
    return books


def paired_difference(a1: list, a2: list) -> dict:
    """Only identical accepted events are paired; do not pair by row number."""

    def key(trade):
        return trade.symbol, trade.side, trade.signal_time, trade.entry_time

    first = {key(t): t.net_r for t in a1}
    second = {key(t): t.net_r for t in a2}
    common = sorted(first.keys() & second.keys())
    differences = np.array([second[k] - first[k] for k in common])
    return {
        "events": len(common),
        "unmatched_a1": len(first) - len(common),
        "unmatched_a2": len(second) - len(common),
        "expectancy_r": float(differences.mean()) if len(differences) else None,
        "bootstrap_lower_97_5_r": hb.bootstrap_lower(differences),
        "verdict": "INFORMATION_ONLY",
    }


def _mean(trades, attribute):
    return float(np.mean([getattr(t, attribute) for t in trades])) if trades else None


def build_report(books: dict, explore: dict | None, split: str, symbols) -> dict:
    """Reuse sign/holdout metrics; universe means loaded inputs, not trade events."""
    complete = set(hb.SYMBOLS).issubset(symbols)
    rows = {}
    for variant, trades in books.items():
        prior = explore[variant] if explore is not None else None
        # Reuse strict holdout PF > 1.1, but not its trade-based universe verdict.
        inherited = hb.summarize_hypothesis(trades, [], prior, split)
        net = np.array([t.net_r for t in trades])
        lower = bootstrap_lower(net, 0.0083)
        criteria = {
            "trades_ge_100": len(trades) >= 100,
            "net_gt_0": inherited["expectancy_r"] is not None
            and inherited["expectancy_r"] > 0,
            "lower_99_17_gt_0": lower is not None and lower > 0,
            "same_sign_ge_6": inherited["same_sign_symbols"] >= 6,
            "same_sign_explore": inherited["criteria"].get("5") == "PASS",
        }
        if split == "holdout":
            criteria = {
                key: value == "PASS" for key, value in inherited["criteria"].items()
            }
        distances = np.array([t.risk_pct for t in trades])
        rows[variant] = {
            "trades": len(trades),
            "win_rate_pct": inherited.get("win_rate_pct"),
            "gross_expectancy_r": _mean(trades, "gross_r"),
            "cost_expectancy_r": _mean(trades, "cost_r"),
            "net_expectancy_r": inherited["expectancy_r"],
            "profit_factor": inherited.get("profit_factor"),
            "bootstrap_lower_99_17_r": lower,
            "per_symbol_net_r": inherited["per_symbol_expectancy_r"],
            "same_sign_symbols": inherited["same_sign_symbols"],
            "explore_net_r": inherited["explore_expectancy_r"],
            "stop_distance_pct": {
                name: float(np.quantile(distances, q)) if len(distances) else None
                for name, q in (
                    ("min", 0),
                    ("p25", 0.25),
                    ("median", 0.5),
                    ("p75", 0.75),
                    ("max", 1),
                )
            },
            "criteria": criteria,
            "verdict": (
                "DIAGNOSTIC"
                if not complete or split == "explore"
                else ("PASS" if split == "holdout" else "ELIGIBLE_FOR_HOLDOUT")
                if all(criteria.values())
                else "REJECTED"
            ),
        }
    gross = rows["A0"]["gross_expectancy_r"] if "A0" in rows else None
    diagnostic = split == "explore" or not complete
    gate = (
        "DIAGNOSTIC"
        if diagnostic
        else "NOT_APPLICABLE"
        if split == "holdout"
        else ("PASS" if gross is not None and gross > 0 else "FAIL_NO_SHADOW_CHANGE")
    )
    if gate == "FAIL_NO_SHADOW_CHANGE":
        for row in rows.values():
            row["verdict"] = "REJECTED"
    return {
        "split": split,
        "seed": hb.SEED,
        "loaded_symbols": list(symbols),
        "universe_complete": complete,
        "gross_edge_gate": gate,
        "variants": rows,
        "paired_a2_minus_a1": paired_difference(books["A1"], books["A2"])
        if "A1" in books and "A2" in books
        else None,
    }


def _run(symbols, split, variants=None, workers=1):
    datasets = hb.load_split(symbols, split)
    loaded = [symbol for symbol in symbols if symbol in datasets]
    books = {variant: [] for variant in (VARIANTS if variants is None else variants)}
    context = (
        ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn"))
        if workers > 1
        else nullcontext()
    )
    with context as pool:
        pending = (
            {
                symbol: pool.submit(
                    backtest_symbol, symbol, datasets.pop(symbol), variants
                )
                for symbol in loaded
            }
            if pool is not None
            else {}
        )
        for symbol in loaded:
            print(f"{split}: {symbol}", file=sys.stderr)
            current = (
                backtest_symbol(symbol, datasets.pop(symbol), variants)
                if pool is None
                else pending.pop(symbol).result()
            )
            for variant in books:
                books[variant].extend(hb.select_split(current[variant], split))
    return books, loaded


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--symbols",
        nargs="+",
        choices=hb.SYMBOLS,
        default=list(hb.SYMBOLS),
        help="All eight for verdicts; subsets diagnostic only",
    )
    parser.add_argument(
        "--split",
        choices=hb.SPLITS,
        default="explore",
        help="Validate also runs/reports Explore; Holdout only simulates Validate survivors",
    )
    parser.add_argument(
        "--json", action="store_true", help="Print JSON to stdout; never writes files"
    )
    parser.add_argument(
        "--confirm-holdout",
        action="store_true",
        help="Explicit single-use holdout decision, Validate survivors only",
    )
    parser.add_argument(
        "--workers",
        type=hb.positive_workers,
        default=1,
        help="Per-symbol processes (default: 1, sequential); recommend at most 4 with ~3 GB free RAM",
    )
    args = parser.parse_args(argv)
    if args.split == "holdout":
        # Reuse the existing refusal guards before any data access.
        if not args.confirm_holdout:
            return hb.main(["--split", "holdout"])
        if set(args.symbols) != set(hb.SYMBOLS):
            return hb.main(
                ["--split", "holdout", "--confirm-holdout", "--symbols", *args.symbols]
            )
    symbols = [s for s in hb.SYMBOLS if s in args.symbols]
    try:
        explore, explore_symbols = _run(symbols, "explore", workers=args.workers)
        explore_report = build_report(explore, None, "explore", explore_symbols)
        if args.split == "explore":
            report = explore_report
        else:
            current, loaded = _run(symbols, "validate", workers=args.workers)
            # Both splits must have the full inputs; absent events are allowed.
            validated_symbols = [s for s in loaded if s in explore_symbols]
            report = build_report(current, explore, "validate", validated_symbols)
            report["explore"] = explore_report
        if args.split == "holdout":
            eligible = [
                v
                for v, r in report["variants"].items()
                if r["verdict"] == "ELIGIBLE_FOR_HOLDOUT"
            ]
            if not eligible:
                raise ValueError("No variant passed Validate; Holdout data not read")
            print(
                "WARNING: Holdout is single-use; run exactly once, only by explicit decision.",
                file=sys.stderr,
            )
            current, loaded = _run(symbols, "holdout", eligible, args.workers)
            report = build_report(current, explore, "holdout", loaded)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    report["symbols"] = symbols
    # Both modes retain all unrounded evidence and every decision-rule verdict.
    print(json.dumps(report, indent=2 if args.json else None, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
