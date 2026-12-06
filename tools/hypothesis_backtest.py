#!/usr/bin/env python3
"""Frozen, OFFLINE/read-only test of docs/research/prereg-ema-hypotheses.md.

Usage: python -m tools.hypothesis_backtest --split explore [--json]
       python -m tools.hypothesis_backtest --split validate [--symbols BTCUSDT ...]
       Add --workers N for per-symbol processes (default 1; at most 4 recommended).

No downloads, runtime configuration, DB, exchange, reports or state files. Only
existing complete monthly CSVs are read. Holdout requires --confirm-holdout,
passing Validate, and an explicit human decision; this read-only program cannot
persist a single-use receipt. Never use holdout to tune parameters.

Conservative resolutions of registration ambiguities (fixed before results):
* Bollinger uses SMA20 +/- 2 sample standard deviations (ddof=1, wider bands);
  EMA20 uses adjust=False and needs 20 closed 5m bars. Indicators restart at each
  split; no warm-up data outside the registered split is read.
* H1 geometry and its 0.2% minimum distance use the slipped entry price. A gap
  past the EMA, or an H2 slipped fill outside the prior range, is not tradable.
  H2 level equality is skipped (zero reward/risk). No incomplete timeout window
  is admitted: trades cannot use candles outside their split.
* Gross uses raw prices; cost includes fees plus both sides' slippage.
  Fees follow ttf_backtest: fee * (entry_fill + exit_fill) / initial risk.
  Slippage is adverse on BOTH sides, including TP (the registration's per-side
  requirement overrides TTF's unslipped limit TP); SL gaps fill at the worse open.
* Baseline preserves each accepted event's entry time, risk and reward distances,
  mirroring them around its own slipped entry if the seeded direction differs.
  Only hypothesis exits gate events. Baseline is a paired counterfactual, may
  overlap, and is NOT an executable single-position book. RNG resets per split;
  symbols use the registration's fixed order, independent of CLI argument order.
* Bootstrap is an IID trade bootstrap, 10,000 resamples, lower 2.5% quantile
  (linear interpolation), seed 20261103; bounded batches only limit memory.
* Criterion 4 counts symbols with the aggregate expectancy's NONZERO sign; absent
  symbols do not count. Criterion 5 needs nonzero signs in Explore and Validate.
  Explore-only criteria are diagnostic, not acceptance; unavailable criterion 5
  is FAIL with an explicit reason. Validate recomputes Explore without Holdout.

Signal timestamps label the source candle's OPEN, as in ttf_backtest; H1's
signal is available only at that candle's close, its next 5m open. H2 reads
only the previous closed hour's levels and the current hour's opening price.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from concurrent.futures import ProcessPoolExecutor
from contextlib import nullcontext
from multiprocessing import get_context
from pathlib import Path

import numpy as np
import pandas as pd

from tools.ttf_backtest import (
    DEFAULT_CACHE_DIR,
    TTFTrade,
    load_candles_file,
    normalize_candles,
    resample_closed,
    split_chronological,
    summarize,
)

SYMBOLS = (
    "ADAUSDT",
    "BNBUSDT",
    "BTCUSDT",
    "DOGEUSDT",
    "ETHUSDT",
    "LINKUSDT",
    "SOLUSDT",
    "XRPUSDT",
)
SPLITS = {
    "explore": ("2025-05-01", "2026-03-01"),
    "validate": ("2026-03-01", "2026-07-01"),
    "holdout": ("2026-07-01", "2026-10-01"),
}
SEED = 20261103
FEE = 0.0005
SLIPPAGE = 0.0005


def load_split(
    symbols: list[str], split: str, cache_dir: Path = DEFAULT_CACHE_DIR
) -> dict[str, pd.DataFrame]:
    """Read exact monthly files with TTF normalization; fail closed on missing data."""
    start, end = (pd.Timestamp(value, tz="UTC") for value in SPLITS[split])
    months = pd.period_range(
        start.strftime("%Y-%m"),
        (end - pd.Timedelta(days=1)).strftime("%Y-%m"),
        freq="M",
    )
    paths = {
        symbol: [cache_dir / f"{symbol}-1m-{month}.csv" for month in months]
        for symbol in symbols
    }
    missing = [
        str(path) for files in paths.values() for path in files if not path.is_file()
    ]
    if missing:
        raise ValueError(
            "Missing registered data (no downloads): " + ", ".join(missing)
        )
    datasets = {}
    for symbol, files in paths.items():
        frames = []
        for path, month in zip(files, months):
            frame = load_candles_file(path)
            month_start = pd.Timestamp(str(month), tz="UTC")
            month_end = month_start + pd.offsets.MonthBegin(1)
            expected = pd.date_range(
                month_start, month_end, freq="1min", inclusive="left"
            )
            if not pd.DatetimeIndex(frame["time"]).equals(expected):
                raise ValueError(f"Incomplete registered month: {path}")
            frames.append(frame)
        datasets[symbol] = normalize_candles(pd.concat(frames, ignore_index=True))
    return datasets


def select_split(trades: list[TTFTrade], split: str) -> list[TTFTrade]:
    """Use TTF ordering with fixed calendar cuts, NEVER its 70/30 default."""
    ordered, _ = split_chronological(trades, train_frac=1.0)
    start, end = (pd.Timestamp(value, tz="UTC") for value in SPLITS[split])
    return [t for t in ordered if start <= pd.Timestamp(t.entry_time) < end]


def _trade(
    symbol: str,
    side: str,
    signal_time: str,
    signal_price: float,
    entry_idx: int,
    last_idx: int,
    entry: float,
    sl: float,
    tp: float,
    times: pd.Series,
    prices: np.ndarray,
) -> tuple[TTFTrade, int]:
    """Fixed geometry, 1m SL-first exits, adverse per-side fills; no runtime imports."""
    direction = 1 if side == "BUY" else -1
    risk = abs(entry - sl)
    mfe = mae = 0.0
    reason = "TIME"
    j = last_idx
    raw_exit = float(prices[last_idx, 3])
    for j in range(entry_idx, last_idx + 1):
        open_, high, low, close = prices[j]
        mfe = max(mfe, ((high - entry) if direction == 1 else (entry - low)) / risk)
        mae = max(mae, ((entry - low) if direction == 1 else (high - entry)) / risk)
        if (low <= sl) if direction == 1 else (high >= sl):
            raw_exit = min(sl, open_) if direction == 1 else max(sl, open_)
            reason = "SL"
            break
        if (high >= tp) if direction == 1 else (low <= tp):
            raw_exit = tp
            reason = "TP"
            break
        raw_exit = float(close)
    fill = raw_exit * (1 - direction * SLIPPAGE)
    raw_entry = float(prices[entry_idx, 0])
    gross_r = direction * (raw_exit - raw_entry) / risk
    cost_r = (
        FEE * (entry + fill) + direction * (entry - raw_entry + raw_exit - fill)
    ) / risk
    exit_time = times.iloc[j] + (
        pd.Timedelta(minutes=1) if reason == "TIME" else pd.Timedelta(0)
    )
    return TTFTrade(
        symbol=symbol,
        side=side,
        signal_time=signal_time,
        entry_time=str(times.iloc[entry_idx]),
        exit_time=str(exit_time),
        signal_price=signal_price,
        entry_price=entry,
        stop_loss=sl,
        take_profit=tp,
        exit_price=fill,
        exit_reason=reason,
        risk_pct=risk / entry * 100,
        gross_r=gross_r,
        cost_r=cost_r,
        net_r=gross_r - cost_r,
        bars_held=j - entry_idx + 1,
        mfe_r=mfe,
        mae_r=mae,
    ), j


def backtest_symbol(
    symbol: str,
    candles: pd.DataFrame,
    hypothesis: str,
    rng: np.random.Generator | None = None,
) -> tuple[list[TTFTrade], list[TTFTrade]]:
    """One hypothesis position; paired counterfactual baseline trades may overlap."""
    return _backtest_symbol(symbol, candles, hypothesis, rng)


def _backtest_symbol(symbol, candles, hypothesis, rng=None, *, both_baselines=False):
    """Workers compute both coin outcomes; only the parent consumes the legacy RNG."""
    if hypothesis not in {"H1", "H2"}:
        raise ValueError("hypothesis must be H1 or H2")
    source = normalize_candles(candles)
    if source.empty:
        return [], []
    if not source["time"].diff().iloc[1:].eq(pd.Timedelta(minutes=1)).all():
        raise ValueError("Expected contiguous closed 1m candles")
    minutes = 5 if hypothesis == "H1" else 60
    rule = f"{minutes}min"
    frame = resample_closed(source, rule)
    # resample_closed labels open times; neither partial edge is a closed candle.
    source_start = source["time"].iloc[0]
    source_end = source["time"].iloc[-1] + pd.Timedelta(minutes=1)
    frame = frame[
        (frame["time"] >= source_start)
        & (frame["time"] + pd.Timedelta(minutes=minutes) <= source_end)
    ].reset_index(drop=True)
    if len(frame) < 2:
        return [], []
    closes = frame["close"]
    if hypothesis == "H1":
        mean = closes.rolling(20, min_periods=20).mean()
        std = closes.rolling(20, min_periods=20).std(ddof=1)
        ema = closes.ewm(span=20, adjust=False, min_periods=20).mean().to_numpy()
        sides = np.where(
            closes > mean + 2 * std,
            -1,
            np.where(closes < mean - 2 * std, 1, 0),
        )
    else:
        mid = (frame["high"].shift(1) + frame["low"].shift(1)) / 2
        sides = np.where(frame["open"] > mid, 1, np.where(frame["open"] < mid, -1, 0))
    rng = rng if rng is not None else np.random.default_rng(SEED)
    times = source["time"]
    prices = source[["open", "high", "low", "close"]].to_numpy(float)
    entries = times.searchsorted(
        frame["time"] + pd.Timedelta(minutes=minutes)
        if hypothesis == "H1"
        else frame["time"]
    )
    actual, baseline = [], []
    next_free = 0
    for i in np.flatnonzero(sides):
        idx = int(entries[i])
        last = idx + 59  # H1: 12 x 5m; H2: current hour only.
        if idx < next_free or last >= len(source):
            continue
        direction = int(sides[i])
        side = "BUY" if direction == 1 else "SELL"
        open_ = float(prices[idx, 0])
        entry = open_ * (1 + direction * SLIPPAGE)
        if hypothesis == "H1":
            tp = float(ema[i])
            reward = (tp - entry) * direction
            if reward <= 0 or reward / entry < 0.002:
                continue
            sl = entry - direction * reward
            signal_idx = i
        else:
            high = float(frame["high"].iloc[i - 1])
            low = float(frame["low"].iloc[i - 1])
            if not low < open_ < high or not low < entry < high:
                continue
            tp, sl = (high, low) if direction == 1 else (low, high)
            signal_idx = i - 1
        risk, reward = abs(entry - sl), abs(tp - entry)
        signal_time = str(frame["time"].iloc[signal_idx])
        signal_price = float(closes.iloc[signal_idx])
        trade, exit_idx = _trade(
            symbol,
            side,
            signal_time,
            signal_price,
            idx,
            last,
            entry,
            sl,
            tp,
            times,
            prices,
        )
        directions = (1, -1) if both_baselines else (1 if rng.integers(0, 2) else -1,)
        candidates = []
        for baseline_direction in directions:
            baseline_entry = open_ * (1 + baseline_direction * SLIPPAGE)
            baseline_sl = baseline_entry - baseline_direction * risk
            baseline_tp = baseline_entry + baseline_direction * reward
            if baseline_direction == direction:
                # Preserve absolute H2 levels (avoid cancellation round-off).
                baseline_sl, baseline_tp = sl, tp
            counterfactual, _ = _trade(
                symbol,
                "BUY" if baseline_direction == 1 else "SELL",
                signal_time,
                signal_price,
                idx,
                last,
                baseline_entry,
                baseline_sl,
                baseline_tp,
                times,
                prices,
            )
            candidates.append(counterfactual)
        actual.append(trade)
        baseline.append(candidates if both_baselines else candidates[0])
        # Only the hypothesis book gates events, never either coin outcome.
        next_free = exit_idx + 1
    return actual, baseline


def bootstrap_lower(net: np.ndarray) -> float | None:
    """97.5% one-sided IID bootstrap lower bound, frozen seed and 10,000 draws."""
    if not len(net):
        return None
    rng = np.random.default_rng(SEED)
    means = np.empty(10000)
    batch_size = min(64, max(1, 1_000_000 // len(net)))
    for start in range(0, 10000, batch_size):
        count = min(batch_size, 10000 - start)
        means[start : start + count] = rng.choice(net, size=(count, len(net))).mean(
            axis=1
        )
    return float(np.quantile(means, 0.025))


def _expectancy(trades: list[TTFTrade]) -> float | None:
    return float(np.mean([t.net_r for t in trades])) if trades else None


def summarize_hypothesis(
    trades: list[TTFTrade],
    baseline: list[TTFTrade],
    explore: list[TTFTrade] | None,
    split: str,
) -> dict:
    """TTF summary style, but registered gates on UNROUNDED measurements only."""
    summary = summarize(trades)
    # Registration has no account-sizing assumption; retain only trade/R metrics.
    summary.pop("approx_account_return_pct", None)
    summary.pop("approx_account_max_dd_pct", None)
    expectancy = _expectancy(trades)
    baseline_expectancy = _expectancy(baseline)
    lower = bootstrap_lower(np.array([t.net_r for t in trades]))
    per_symbol = {
        symbol: _expectancy([t for t in trades if t.symbol == symbol])
        for symbol in SYMBOLS
    }
    same_sign = sum(
        value is not None and expectancy is not None and value * expectancy > 0
        for value in per_symbol.values()
    )
    explore_expectancy = _expectancy(explore or [])
    criteria = {
        "1": len(trades) >= 100,
        "2": (
            expectancy is not None
            and expectancy > 0
            and lower is not None
            and lower > 0
        ),
        "3": (
            expectancy is not None
            and baseline_expectancy is not None
            and expectancy > baseline_expectancy
        ),
        "4": same_sign >= 6,
        "5": (
            split == "validate"
            and expectancy is not None
            and explore_expectancy is not None
            and expectancy * explore_expectancy > 0
        ),
    }
    # Retain TTF's rounded presentation fields; expose exact evidence for gate auditing.
    summary.update(
        expectancy_r=expectancy,
        bootstrap_lower_97_5_r=lower,
        baseline_expectancy_r=baseline_expectancy,
        baseline_trades=len(baseline),
        baseline_kind="paired_counterfactual",
        per_symbol_expectancy_r=per_symbol,
        same_sign_symbols=int(same_sign),
        explore_expectancy_r=explore_expectancy,
        criteria={
            key: "PASS" if passed else "FAIL" for key, passed in criteria.items()
        },
        verdict="PASS" if all(criteria.values()) else "FAIL",
        acceptance_split="validate",
    )
    if split == "explore":
        summary["note"] = (
            "Diagnostic only; criterion 5 FAIL: Validate not evaluated (explore-only)."
        )
    if split == "holdout":
        net = [t.net_r for t in trades]
        loss = -sum(value for value in net if value < 0)
        profit = sum(value for value in net if value > 0)
        pf = profit / loss if loss else (math.inf if profit else 0.0)
        holdout = {
            "expectancy_gt_0": expectancy is not None and expectancy > 0,
            "profit_factor_gt_1_1": pf > 1.1,
        }
        summary["criteria"] = {
            key: "PASS" if passed else "FAIL" for key, passed in holdout.items()
        }
        summary["verdict"] = "PASS" if all(holdout.values()) else "FAIL"
        summary["acceptance_split"] = "holdout"
    if not set(SYMBOLS).issubset(t.symbol for t in trades):
        summary["verdict"] = "DIAGNOSTIC"
        summary["note"] = (
            "Diagnostic only: incomplete registered eight-symbol universe."
        )
    return summary


def positive_workers(value: str) -> int:
    """Argparse type shared by the two offline backtests."""
    workers = int(value)
    if workers < 1:
        raise argparse.ArgumentTypeError("workers must be at least 1")
    return workers


def _run(
    datasets: dict[str, pd.DataFrame],
    split: str,
    workers: int = 1,
    hypotheses=("H1", "H2"),
) -> dict:
    results = {}
    # Spawn avoids forking NumPy/BLAS threads or inheriting all loaded datasets.
    context = (
        ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn"))
        if workers > 1
        else nullcontext()
    )
    with context as pool:
        for hypothesis in hypotheses:
            actual, baseline = [], []
            rng = np.random.default_rng(SEED)
            # Submit independent symbols, but always consume in registered order.
            pending = (
                {
                    symbol: pool.submit(
                        _backtest_symbol,
                        symbol,
                        datasets[symbol],
                        hypothesis,
                        both_baselines=True,
                    )
                    for symbol in SYMBOLS
                    if symbol in datasets
                }
                if pool is not None
                else {}
            )
            for symbol in SYMBOLS:
                if symbol not in datasets:
                    continue
                if pool is None:
                    a, b = backtest_symbol(symbol, datasets[symbol], hypothesis, rng)
                else:
                    a, candidates = pending.pop(symbol).result()
                    # Scalar draws preserve NumPy's buffered integer stream exactly,
                    # including symbol boundaries and odd event counts. No reseeding.
                    b = [pair[0 if rng.integers(0, 2) else 1] for pair in candidates]
                actual.extend(a)
                baseline.extend(b)
            # Holdout's legacy path keeps symbol order rather than select_split.
            results[hypothesis] = (
                (actual, baseline)
                if split == "holdout"
                else (select_split(actual, split), select_split(baseline, split))
            )
    return results


def print_report(report: dict) -> None:
    print(f"=== Registered EMA/candle hypotheses: {report['split']} ===")
    for hypothesis, row in report["hypotheses"].items():
        print(
            f"{hypothesis} trades={row['trades']} WR={row.get('win_rate_pct')}% "
            f"E={row['expectancy_r']}R CI97.5_lower={row['bootstrap_lower_97_5_r']}R "
            f"PF={row.get('profit_factor')} baseline_E={row['baseline_expectancy_r']}R "
            f"baseline_kind={row['baseline_kind']} "
            f"same_sign={row['same_sign_symbols']}/8 -> {row['verdict']}"
        )
        print(
            "  criteria: "
            + " ".join(f"{key}={value}" for key, value in row["criteria"].items())
        )
        print(
            "  per_symbol_E: "
            + json.dumps(row["per_symbol_expectancy_r"], sort_keys=True)
        )
        if "note" in row:
            print("  " + row["note"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--symbols",
        nargs="+",
        choices=SYMBOLS,
        default=list(SYMBOLS),
        help="All eight required for acceptance/holdout; subsets are diagnostic only",
    )
    parser.add_argument(
        "--split",
        choices=SPLITS,
        default="explore",
        help="Fixed calendar split; validate also evaluates Explore for criterion 5",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print report as JSON to stdout; never writes files",
    )
    parser.add_argument(
        "--confirm-holdout",
        action="store_true",
        help="Explicit single-use holdout decision; only Validate survivors are tested",
    )
    parser.add_argument(
        "--workers",
        type=positive_workers,
        default=1,
        help="Per-symbol processes (default: 1, sequential); recommend at most 4 with ~3 GB free RAM",
    )
    args = parser.parse_args(argv)
    if args.split == "holdout" and not args.confirm_holdout:
        parser.error("holdout requires --confirm-holdout; it is single-use")
    if args.split == "holdout" and set(args.symbols) != set(SYMBOLS):
        print("error: holdout requires all eight registered symbols", file=sys.stderr)
        return 2
    if args.split == "holdout":
        print(
            "WARNING: Holdout is single-use; run exactly once, only by explicit decision.",
            file=sys.stderr,
        )
    symbols = [symbol for symbol in SYMBOLS if symbol in args.symbols]
    try:
        explore = _run(load_split(symbols, "explore"), "explore", args.workers)
        if args.split == "explore":
            current = explore
        else:
            current = _run(load_split(symbols, "validate"), "validate", args.workers)
        eligible = ["H1", "H2"]
        if args.split == "holdout":
            eligible = [
                h
                for h in eligible
                if summarize_hypothesis(*current[h], explore[h][0], "validate")[
                    "verdict"
                ]
                == "PASS"
            ]
            if not eligible:
                raise ValueError("No hypothesis passed Validate; Holdout data not read")
            # Load only after eligibility, simulate only survivors.
            datasets = load_split(symbols, "holdout")
            missing = [symbol for symbol in symbols if symbol not in datasets]
            if missing:
                raise ValueError(
                    "Missing registered holdout symbols: " + ", ".join(missing)
                )
            current = _run(datasets, "holdout", args.workers, hypotheses=eligible)
        report = {
            "split": args.split,
            "symbols": symbols,
            "seed": SEED,
            "hypotheses": {
                h: summarize_hypothesis(
                    *current[h],
                    explore[h][0] if args.split != "explore" else None,
                    args.split,
                )
                for h in eligible
            },
        }
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2, allow_nan=False))
    else:
        print_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
