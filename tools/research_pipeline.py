#!/usr/bin/env python3
"""Precomputed-signal research pipeline for the TTF stop/cost experiment.

Reuses the legacy engine's own functions; the only new decision is WHEN they run.
Signals and structural levels are computed once per (symbol, split) and cached,
then each exit variant replays cheaply over that event table.

Usage: python -m tools.research_pipeline --split explore|validate [--json]
       Add --workers N for per-symbol processes (default 1; at most 4 recommended).
       Add --rebuild to ignore the signal cache.
       Add --dump-trades to also write one parquet of per-trade operations per
       (symbol, split, variant) under reports/research_cache/trades/ (the horizon
       study needs per-trade MFE/MAE; the aggregate report is byte-identical).
       Add --exit-study to run the registered nine-policy exit study
       (docs/research/prereg-exit-policy.md) over A0's fixed accepted entries and
       print its per-policy report instead of the aggregate one.

Why this is exact, not approximate: `evaluate_ttf_signal` documents "No input/state
mutation or I/O" and `consumed_setups` has one single effect, suppressing `d.side`
when the setup_key was already consumed. Precomputing with an empty consumed set and
replaying that suppression through `reserve_setup` is therefore equivalent. The legacy
entry order is preserved (occupancy gate, setup reservation, exit simulation), and the
hard-stop exit hook is copied verbatim from `tools/stop_cost_backtest.py`.

Offline and read-only with respect to market data: it never downloads, never reads
runtime/environment configuration (`OfflineParams` supplies the checked-in defaults),
and writes only inside `reports/` (gitignored). Holdout keeps the legacy guards and is
never read here.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from concurrent.futures import ProcessPoolExecutor
from contextlib import nullcontext
from dataclasses import asdict, dataclass, fields, replace
from multiprocessing import get_context
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from tools import hypothesis_backtest as hb
from tools import stop_cost_backtest as sc
from tools import ttf_backtest as ttf

CACHE_VERSION = 1
CACHE_ROOT = Path("reports/research_cache")

SIGNAL_COLUMNS = [
    "bar_idx",
    "entry_idx",
    "signal_time_ms",
    "side",
    "setup_key",
    "signal_price",
    "suggested_sl",
    "stop_loss",
    "take_profit",
    "entry_price",
    "risk_at_fill",
]

# Exactly the TTFTrade fields: the horizon study reads these names per trade.
TRADE_COLUMNS = [field.name for field in fields(ttf.TTFTrade)]

# R-PARITY tolerance: P0 must reproduce A0 field by field, or the study is void.
PARITY_TOLERANCE = 1e-9
PARITY_NUMERIC_FIELDS = (
    "entry_price",
    "stop_loss",
    "take_profit",
    "exit_price",
    "risk_pct",
    "gross_r",
    "cost_r",
    "net_r",
    "mfe_r",
    "mae_r",
)
PARITY_EXACT_FIELDS = (
    "symbol",
    "side",
    "signal_time",
    "entry_time",
    "exit_time",
    "exit_reason",
    "bars_held",
)


@dataclass(frozen=True)
class EntryContext:
    """One accepted A0 entry: enough state to re-simulate it with no other context."""

    symbol: str
    bar_idx: int
    entry_idx: int
    side: str
    entry_price: float
    stop_loss: float
    take_profit: float
    signal_time: str
    entry_time: str
    risk_at_fill: float
    # Not needed to re-simulate; kept so the trade record reproduces A0's fields.
    signal_price: float


@dataclass(frozen=True)
class ExitPolicy:
    """One registered exit policy: only the fields it names differ from A0."""

    name: str
    max_hold_minutes: int | None = None
    trailing_enabled: bool | None = None
    target_r: float | None = None
    unreachable_tp: bool = False

    def params(self, base):
        """A0's parameters with exactly this policy's stated changes applied."""
        changes = {}
        if self.max_hold_minutes is not None:
            changes["max_hold_minutes"] = self.max_hold_minutes
        if self.trailing_enabled is not None:
            changes["trailing_enabled"] = self.trailing_enabled
        return replace(base, **changes) if changes else base

    def target(self, entry: float, sl: float, tp: float, direction: int) -> float:
        """A0's target, or the k-times-risk target, or an unreachable one.

        An unreachable target must be direction-aware: `_simulate_exit` reads BUY as
        `high >= tp` and SELL as `low <= tp`, so only +inf/-inf disables each side.
        """
        if self.unreachable_tp:
            return math.inf if direction == 1 else -math.inf
        if self.target_r is None:
            return tp
        return entry + direction * self.target_r * abs(entry - sl)


# The nine registered policies (prereg-exit-policy.md). No grid, no extra candidates.
EXIT_POLICIES = {
    "P0": ExitPolicy("P0"),
    **{
        f"T{minutes}": ExitPolicy(
            f"T{minutes}",
            max_hold_minutes=minutes,
            trailing_enabled=False,
            unreachable_tp=True,
        )
        for minutes in (15, 30, 60, 120, 240)
    },
    **{
        f"R{multiple:.0f}": ExitPolicy(
            f"R{multiple:.0f}", trailing_enabled=False, target_r=multiple
        )
        for multiple in (1.0, 2.0, 3.0)
    },
}


def offline_params() -> "sc.OfflineParams":
    """Checked-in defaults only; no runtime/environment configuration."""
    return sc.OfflineParams(fee_rate=hb.FEE, slippage_pct=hb.SLIPPAGE)


def param_fingerprint(params) -> str:
    """Stable short hash so a changed default invalidates the cache by filename."""
    payload = {"version": CACHE_VERSION, "params": asdict(params)}
    payload["signal"] = asdict(params.signal_params())
    raw = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


def _ns(series: pd.Series) -> np.ndarray:
    """Nanosegundos UTC como int64: evita arrays object con fechas tz-aware."""
    return (
        series.dt.tz_convert("UTC")
        .dt.tz_localize(None)
        .to_numpy("datetime64[ns]")
        .astype(np.int64)
    )


def setup_token(symbol: str, setup_key) -> str:
    """Injective, type-tagged string encoding of the legacy tuple key.

    The type tag keeps `None` distinct from the string `"None"`, which mattered
    because a setup_key part can legitimately be absent.
    """

    def part(value) -> list[str]:
        return [type(value).__name__, str(value)]

    return json.dumps([part(symbol), *[part(item) for item in tuple(setup_key)[1:]]])


def prepare_frames(raw: pd.DataFrame, params):
    """The exact resampling the legacy engine performs, before its bar loop."""
    source = ttf.normalize_candles(raw)
    if source.empty:
        return None
    df_5m = ttf.resample_closed(source, params.tf_struct)
    df_1h = ttf.resample_closed(source, params.tf_bias)
    df_trigger = ttf.resample_closed(source, params.tf_trigger)
    source_end = source["time"].iloc[-1] + pd.Timedelta(minutes=1)
    df_trigger = df_trigger[
        df_trigger["time"] + pd.Timedelta(params.tf_trigger) <= source_end
    ].reset_index(drop=True)
    return SimpleNamespace(
        df_5m=df_5m,
        df_1h=df_1h,
        df_trigger=df_trigger,
        t1=_ns(df_trigger["time"]),
        o=df_trigger["open"].to_numpy(float),
        h=df_trigger["high"].to_numpy(float),
        low=df_trigger["low"].to_numpy(float),
        c=df_trigger["close"].to_numpy(float),
        close_5m=_ns(df_5m["time"] + pd.Timedelta(params.tf_struct)),
        close_1h=_ns(df_1h["time"] + pd.Timedelta(params.tf_bias)),
    )


def build_signals(symbol: str, frames, params) -> pd.DataFrame:
    """Every bar the legacy loop could turn into an entry, with its structural levels."""
    close_1m = frames.t1 + pd.Timedelta(params.tf_trigger).value
    signal_params = params.signal_params()
    window = ttf.WINDOW_BARS
    n = len(frames.df_trigger)
    rows: list[dict] = []
    for i in range(window, n - 1):
        now = close_1m[i]
        n1h = int(np.searchsorted(frames.close_1h, now, side="right"))
        n5m = int(np.searchsorted(frames.close_5m, now, side="right"))
        if n1h < 50 or n5m < 50:
            continue
        decision = ttf.evaluate_ttf_signal(
            frames.df_1h.iloc[max(0, n1h - window) : n1h],
            frames.df_5m.iloc[max(0, n5m - window) : n5m],
            frames.df_trigger.iloc[max(0, i + 1 - window) : i + 1],
            symbol=symbol,
            spread=params.spread_pct,
            params=signal_params,
            consumed_setups=(),
        )
        if decision.side not in {"BUY", "SELL"}:
            continue
        if params.session_filter:
            hour_utc = int((int(now) // 3_600_000_000_000) % 24)
            if not 7 <= hour_utc < 22:
                continue
        side = decision.side
        signal_price = decision.entry_price or float(frames.c[i])
        levels = ttf.compute_exit_levels(
            side, signal_price, decision.suggested_sl, params
        )
        if levels is None:
            continue
        sl, tp, _ = levels
        entry_idx = i + 1
        direction = 1.0 if side == "BUY" else -1.0
        entry_price = float(frames.o[entry_idx]) * (
            1.0 + direction * params.slippage_pct
        )
        risk_at_fill = (entry_price - sl) * direction
        if risk_at_fill <= 0 or (tp - entry_price) * direction <= 0:
            continue
        rows.append(
            {
                "bar_idx": i,
                "entry_idx": entry_idx,
                "signal_time_ms": int(frames.t1[i]),
                "side": side,
                "setup_key": setup_token(symbol, decision.setup_key),
                "signal_price": float(signal_price),
                "suggested_sl": float(decision.suggested_sl),
                "stop_loss": float(sl),
                "take_profit": float(tp),
                "entry_price": float(entry_price),
                "risk_at_fill": float(risk_at_fill),
            }
        )
    return pd.DataFrame(rows, columns=SIGNAL_COLUMNS)


def cache_path(symbol: str, split: str, fingerprint: str) -> Path:
    return (
        CACHE_ROOT
        / "signals"
        / f"v{CACHE_VERSION}"
        / split
        / f"{symbol}-{fingerprint}.parquet"
    )


def trades_path(symbol: str, split: str, variant: str, fingerprint: str) -> Path:
    """Same version/split/fingerprint keying as the signal cache, per variant."""
    return (
        CACHE_ROOT
        / "trades"
        / f"v{CACHE_VERSION}"
        / split
        / variant
        / f"{symbol}-{fingerprint}.parquet"
    )


def write_trades(
    symbol: str, split: str, variant: str, trades, fingerprint: str
) -> Path:
    """Persist one variant's per-trade operations; it never feeds back into results."""
    path = trades_path(symbol, split, variant, fingerprint)
    path.parent.mkdir(parents=True, exist_ok=True)
    frame = pd.DataFrame([asdict(trade) for trade in trades], columns=TRADE_COLUMNS)
    frame.to_parquet(path, index=False)
    return path


def load_signals(symbol: str, split: str, raw: pd.DataFrame, params, rebuild: bool):
    """Return (frames, signals), building and persisting the cache on first use."""
    frames = prepare_frames(raw, params)
    if frames is None:
        return None, pd.DataFrame(columns=SIGNAL_COLUMNS)
    path = cache_path(symbol, split, param_fingerprint(params))
    if path.exists() and not rebuild:
        return frames, pd.read_parquet(path)
    signals = build_signals(symbol, frames, params)
    path.parent.mkdir(parents=True, exist_ok=True)
    signals.to_parquet(path, index=False)
    return frames, signals


def _exit_hook(hard_pct, sink, policy: ExitPolicy | None = None):
    """Verbatim from tools/stop_cost_backtest.py: clamps the hard stop, keeps raw prices.

    `policy` only re-parameterizes this same simulation, so friction and the
    SL-first rule are charged once, in one place, for every policy.
    """

    def hook(side, entry_idx, entry, sl, tp, o, high, low, close, params, frame):
        direction = 1 if side == "BUY" else -1
        if hard_pct is not None:
            hard = entry * (1 - direction * hard_pct)
            sl = max(sl, hard) if direction == 1 else min(sl, hard)
        risk = abs(entry - sl)
        exit_params = params if policy is None else policy.params(params)
        if policy is not None:
            tp = policy.target(entry, sl, tp, direction)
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
            replace(exit_params, slippage_pct=0.0),
            frame,
        )
        idx, raw_exit, reason, mfe, mae = result
        fill = raw_exit * (1 - direction * hb.SLIPPAGE)
        raw_entry = float(o[entry_idx])
        gross = direction * (raw_exit - raw_entry) / risk
        cost = (
            hb.FEE * (entry + fill) + direction * (entry - raw_entry + raw_exit - fill)
        ) / risk
        sink.append((sl, tp, risk / entry * 100, gross, cost))
        return idx, fill, reason, mfe, mae

    return hook


def _entry_trade(symbol, frames, close_1m, params, entry, hook, sink):
    """Simulate one entry through `hook`; return its TTFTrade and exit bar index."""
    before = len(sink)
    exit_idx, exit_price, reason, mfe, mae = hook(
        entry.side,
        entry.entry_idx,
        entry.entry_price,
        entry.stop_loss,
        entry.take_profit,
        frames.o,
        frames.h,
        frames.low,
        frames.c,
        params,
        frames.df_trigger,
    )
    if len(sink) > before:
        stop, target, risk_pct, gross, cost = sink[-1]
    else:  # pragma: no cover - the hook always records one measurement
        stop, target = entry.stop_loss, entry.take_profit
        direction = 1.0 if entry.side == "BUY" else -1.0
        risk_pct = entry.risk_at_fill / entry.entry_price * 100.0
        gross = direction * (exit_price - entry.entry_price) / entry.risk_at_fill
        cost = 0.0
    exit_time_idx = (
        close_1m[exit_idx]
        if reason in {"TRAILING", "TIME", "END_OF_DATA"}
        else frames.t1[exit_idx]
    )
    trade = ttf.TTFTrade(
        symbol=symbol,
        side=entry.side,
        signal_time=entry.signal_time,
        entry_time=entry.entry_time,
        exit_time=str(pd.Timestamp(int(exit_time_idx), tz="UTC")),
        signal_price=entry.signal_price,
        entry_price=entry.entry_price,
        stop_loss=float(stop),
        take_profit=float(target),
        exit_price=exit_price,
        exit_reason=reason,
        risk_pct=float(risk_pct),
        gross_r=float(gross),
        cost_r=float(cost),
        net_r=float(gross - cost),
        bars_held=int(exit_idx - entry.entry_idx + 1),
        mfe_r=float(mfe),
        mae_r=float(mae),
    )
    return trade, exit_idx


def replay_variant(
    symbol: str,
    frames,
    signals: pd.DataFrame,
    params,
    variant: str,
    collect_entries: list[EntryContext] | None = None,
):
    """Replay the legacy entry order over the cached table, one variant's exits.

    `collect_entries` is purely additive: when supplied, every accepted entry also
    appends one EntryContext so a later study can re-simulate it in isolation.
    """
    if frames is None or signals is None or signals.empty:
        return []
    hard_pct = sc.VARIANTS[variant]
    sink: list[tuple] = []
    exit_hook = _exit_hook(hard_pct, sink)
    consumed = SimpleNamespace()
    close_1m = frames.t1 + pd.Timedelta(params.tf_trigger).value
    trades: list[ttf.TTFTrade] = []
    next_free_idx = 0
    for row in signals.itertuples(index=False):
        i = int(row.bar_idx)
        if i < next_free_idx:
            continue
        already = getattr(consumed, "_ttf_consumed_setups", ())
        if row.setup_key in already:
            continue
        if not ttf.reserve_setup(consumed, row.setup_key):
            continue
        entry_idx = int(row.entry_idx)
        entry = EntryContext(
            symbol=symbol,
            bar_idx=i,
            entry_idx=entry_idx,
            side=row.side,
            entry_price=float(row.entry_price),
            stop_loss=float(row.stop_loss),
            take_profit=float(row.take_profit),
            signal_time=str(pd.Timestamp(int(frames.t1[i]), tz="UTC")),
            entry_time=str(pd.Timestamp(int(frames.t1[entry_idx]), tz="UTC")),
            risk_at_fill=float(row.risk_at_fill),
            signal_price=float(row.signal_price),
        )
        if collect_entries is not None:
            collect_entries.append(entry)
        trade, exit_idx = _entry_trade(
            symbol, frames, close_1m, params, entry, exit_hook, sink
        )
        trades.append(trade)
        next_free_idx = exit_idx + 1
    return trades


def simulate_policy(symbol, frames, params, entries, policy) -> list:
    """Simulate every entry alone: no occupancy gate and no setup reservation."""
    if frames is None or not entries:
        return []
    sink: list[tuple] = []
    hook = _exit_hook(None, sink, policy=policy)
    close_1m = frames.t1 + pd.Timedelta(params.tf_trigger).value
    return [
        _entry_trade(symbol, frames, close_1m, params, entry, hook, sink)[0]
        for entry in entries
    ]


def study_symbol(
    symbol: str, frames, signals: pd.DataFrame, params, split: str | None = None
) -> dict:
    """Run A0 once, keep its accepted entries fixed, then re-simulate each policy.

    `split` filters by entry time only: it never changes which entries A0 accepted.
    """
    books = {"A0": [], **{name: [] for name in EXIT_POLICIES}}
    if frames is None:
        return books
    entries: list[EntryContext] = []
    a0 = replay_variant(symbol, frames, signals, params, "A0", collect_entries=entries)
    if split is not None:
        a0 = hb.select_split(a0, split)
        entries = hb.select_split(entries, split)
    books["A0"] = a0
    for name, policy in EXIT_POLICIES.items():
        books[name] = simulate_policy(symbol, frames, params, entries, policy)
    return books


def run_study_symbol(symbol: str, raw: pd.DataFrame, split: str, rebuild: bool) -> dict:
    """Cache-or-build signals once, then study every policy on that symbol."""
    params = offline_params()
    frames, signals = load_signals(symbol, split, raw, params, rebuild)
    return study_symbol(symbol, frames, signals, params, split)


def _mean(values) -> float | None:
    array = np.asarray(list(values), dtype=float)
    return float(array.mean()) if array.size else None


def _distribution(values) -> dict:
    array = np.asarray(list(values), dtype=float)
    return {
        name: float(np.quantile(array, q)) if array.size else None
        for name, q in (
            ("min", 0.0),
            ("p25", 0.25),
            ("median", 0.5),
            ("p75", 0.75),
            ("max", 1.0),
        )
    }


def _policy_row(trades, split: str) -> dict:
    """The registered per-policy report: what one policy makes of a fixed entry set."""
    inherited = hb.summarize_hypothesis(trades, [], None, split)
    net = np.array([t.net_r for t in trades])
    return {
        "trades": len(trades),
        "win_rate_pct": inherited.get("win_rate_pct"),
        "gross_expectancy_r": _mean(t.gross_r for t in trades),
        "cost_expectancy_r": _mean(t.cost_r for t in trades),
        "net_expectancy_r": inherited.get("expectancy_r"),
        "profit_factor": inherited.get("profit_factor"),
        "bootstrap_lower_99_17_r": sc.bootstrap_lower(net, 0.0083),
        # gross_r * risk_pct is the raw move as a percentage of the entry price.
        "mean_capture_pct": _mean(t.gross_r * t.risk_pct for t in trades),
        "bars_held": _distribution(t.bars_held for t in trades),
    }


def _parity_anchor(a0, p0) -> dict:
    """R-PARITY: P0 must reproduce A0 operation by operation, or nothing is valid."""
    mismatches = []
    max_delta = 0.0
    for index, (left, right) in enumerate(zip(a0, p0)):
        for name in PARITY_EXACT_FIELDS:
            if getattr(left, name) != getattr(right, name):
                mismatches.append(
                    {
                        "trade": index,
                        "field": name,
                        "a0": getattr(left, name),
                        "p0": getattr(right, name),
                    }
                )
        for name in PARITY_NUMERIC_FIELDS:
            delta = abs(float(getattr(left, name)) - float(getattr(right, name)))
            max_delta = max(max_delta, delta)
            if delta > PARITY_TOLERANCE:
                mismatches.append({"trade": index, "field": name, "delta": delta})
    return {
        "trades_a0": len(a0),
        "trades_p0": len(p0),
        "tolerance": PARITY_TOLERANCE,
        "max_abs_delta": max_delta,
        "fields_compared": [*PARITY_EXACT_FIELDS, *PARITY_NUMERIC_FIELDS],
        "mismatches": mismatches,
        "parity": not mismatches and len(a0) == len(p0),
    }


def study_report(books: dict, split: str) -> dict:
    """The registered report (prereg-exit-policy.md, "Qué se reporta")."""
    return {
        "study": "exit-policy",
        "split": split,
        "policies": {name: _policy_row(books[name], split) for name in EXIT_POLICIES},
        "parity_p0_vs_a0": _parity_anchor(books["A0"], books["P0"]),
    }


def run_symbol(symbol: str, raw: pd.DataFrame, split: str, rebuild: bool) -> dict:
    """Cache-or-build signals once, then replay every variant over them."""
    params = offline_params()
    frames, signals = load_signals(symbol, split, raw, params, rebuild)
    books = {variant: [] for variant in sc.VARIANTS}
    if frames is None:
        return books
    for variant in sc.VARIANTS:
        books[variant] = replay_variant(symbol, frames, signals, params, variant)
    return books


def _run(symbols, split, workers=1, rebuild=False, dump_trades=False):
    datasets = hb.load_split(symbols, split)
    loaded = [symbol for symbol in symbols if symbol in datasets]
    fingerprint = param_fingerprint(offline_params()) if dump_trades else None
    books = {variant: [] for variant in sc.VARIANTS}
    context = (
        ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn"))
        if workers > 1
        else nullcontext()
    )
    with context as pool:
        pending = (
            {
                symbol: pool.submit(
                    run_symbol, symbol, datasets[symbol], split, rebuild
                )
                for symbol in loaded
            }
            if pool is not None
            else {}
        )
        for symbol in loaded:
            print(f"{split}: {symbol}", file=sys.stderr)
            current = (
                run_symbol(symbol, datasets.pop(symbol), split, rebuild)
                if pool is None
                else pending.pop(symbol).result()
            )
            for variant in books:
                selected = hb.select_split(current[variant], split)
                if dump_trades:
                    write_trades(symbol, split, variant, selected, fingerprint)
                books[variant].extend(selected)
    return books, loaded


def _run_study(symbols, split, workers=1, rebuild=False):
    """Same per-symbol cache path as `_run`, studying the nine policies instead."""
    datasets = hb.load_split(symbols, split)
    loaded = [symbol for symbol in symbols if symbol in datasets]
    books = {"A0": [], **{name: [] for name in EXIT_POLICIES}}
    context = (
        ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn"))
        if workers > 1
        else nullcontext()
    )
    with context as pool:
        pending = (
            {
                symbol: pool.submit(
                    run_study_symbol, symbol, datasets[symbol], split, rebuild
                )
                for symbol in loaded
            }
            if pool is not None
            else {}
        )
        for symbol in loaded:
            print(f"{split}: {symbol}", file=sys.stderr)
            current = (
                run_study_symbol(symbol, datasets.pop(symbol), split, rebuild)
                if pool is None
                else pending.pop(symbol).result()
            )
            for name in books:
                books[name].extend(current[name])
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
        choices=("explore", "validate"),
        default="explore",
        help="Validate also runs/reports Explore, as the registered design requires",
    )
    parser.add_argument("--json", action="store_true", help="Print JSON to stdout")
    parser.add_argument(
        "--workers",
        type=hb.positive_workers,
        default=1,
        help="Per-symbol processes (default: 1); recommend at most 4 with ~3 GB free RAM",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Ignore the signal cache and recompute it",
    )
    parser.add_argument(
        "--dump-trades",
        action="store_true",
        help=(
            "Also write one parquet of per-trade operations per (symbol, split, "
            "variant) under reports/research_cache/trades/; adds files only and "
            "leaves the aggregate report untouched"
        ),
    )
    parser.add_argument(
        "--exit-study",
        action="store_true",
        help=(
            "Run the registered nine-policy exit study over A0's fixed accepted "
            "entries (docs/research/prereg-exit-policy.md) and print its "
            "per-policy report instead of the aggregate one; never reads Holdout"
        ),
    )
    args = parser.parse_args(argv)
    if args.exit_study and args.dump_trades:
        parser.error("--dump-trades cannot be combined with --exit-study")
    symbols = [s for s in hb.SYMBOLS if s in args.symbols]
    if args.exit_study:
        studied, study_symbols = _run_study(
            symbols, args.split, workers=args.workers, rebuild=args.rebuild
        )
        study = study_report(studied, args.split)
        study["loaded_symbols"] = study_symbols
        print(json.dumps(study, indent=2, default=str))
        return 0
    explore, explore_symbols = _run(
        symbols,
        "explore",
        workers=args.workers,
        rebuild=args.rebuild,
        dump_trades=args.dump_trades,
    )
    explore_report = sc.build_report(explore, None, "explore", explore_symbols)
    if args.split == "explore":
        report = explore_report
    else:
        current, loaded = _run(
            symbols,
            "validate",
            workers=args.workers,
            rebuild=args.rebuild,
            dump_trades=args.dump_trades,
        )
        validated = [s for s in loaded if s in explore_symbols]
        report = sc.build_report(current, explore, "validate", validated)
        report["explore"] = explore_report
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
