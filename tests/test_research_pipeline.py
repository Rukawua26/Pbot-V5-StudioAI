"""Tests for the precomputed-signal research pipeline.

The fast tests pin the pure helpers and the cache contract. The genuine parity gate
against the legacy engine costs minutes, so it is opt-in:

    PBOT_PARITY_SLOW=1 SNIPER_DISABLE_FILE_TELEMETRY=1 \
        ./.venv/bin/python -m unittest tests.test_research_pipeline
"""

import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pandas as pd

from tools import hypothesis_backtest as hb
from tools import research_pipeline as rp
from tools import ttf_backtest as ttf

SYMBOL = "ADAUSDT"
LEGACY_MONTH = Path("data/ttf_backtest/ADAUSDT-1m-2025-05.csv")
EXPLORE_START = "2025-05-02 07:00"
# Exactly the nine policies frozen in docs/research/prereg-exit-policy.md.
REGISTERED_POLICIES = ["P0", "T15", "T30", "T60", "T120", "T240", "R1", "R2", "R3"]
TIME_POLICIES = {"T15": 15, "T30": 30, "T60": 60, "T120": 120, "T240": 240}
TARGET_POLICIES = {"R1": 1.0, "R2": 2.0, "R3": 3.0}
# Aggregate report of the mocked --dump-trades CLI fixture, captured before the
# exit study existed; proves the study machinery cannot perturb the default run.
AGGREGATE_REPORT_SHA256 = (
    "d132311cbdefa9f7c73861ff86754826b3fc16a35f9e6552b2cd34550e1e6015"
)

# The fields the horizon study (docs/research/prereg-horizon.md) needs per trade.
REQUIRED_TRADE_COLUMNS = [
    "symbol",
    "side",
    "signal_time",
    "entry_time",
    "exit_time",
    "signal_price",
    "entry_price",
    "stop_loss",
    "take_profit",
    "exit_price",
    "exit_reason",
    "risk_pct",
    "gross_r",
    "cost_r",
    "net_r",
    "bars_held",
    "mfe_r",
    "mae_r",
]


def ramp_candles(bars=600):
    stamps = pd.date_range("2025-05-01 07:00", periods=bars, freq="1min", tz="UTC")
    price = pd.Series(range(bars), dtype=float) * 0.01 + 100.0
    return pd.DataFrame(
        {
            "time": stamps,
            "open": price,
            "high": price + 0.05,
            "low": price - 0.05,
            "close": price,
            "volume": 10.0,
        }
    )


def sample_trade(net_r=1.0, bars_held=7, side="BUY"):
    """A plausible TTFTrade inside the Explore window; used to pin the dump shape."""
    direction = 1.0 if side == "BUY" else -1.0
    return ttf.TTFTrade(
        symbol=SYMBOL,
        side=side,
        signal_time="2025-05-02T07:04:00+00:00",
        entry_time="2025-05-02T07:05:00+00:00",
        exit_time="2025-05-02T07:12:00+00:00",
        signal_price=100.0,
        entry_price=100.0,
        stop_loss=100.0 - direction,
        take_profit=100.0 + 2.0 * direction,
        exit_price=100.0 + direction * net_r,
        exit_reason="TRAILING",
        risk_pct=1.0,
        gross_r=net_r + 0.1,
        cost_r=0.1,
        net_r=net_r,
        bars_held=bars_held,
        mfe_r=max(net_r, 0.5),
        mae_r=-0.25,
    )


def synthetic_frames(bars=300, price=100.0, wick=0.02, overrides=None):
    """Flat 1m path in the Explore window with per-bar overrides.

    ``overrides`` maps a bar index to ``(open, high, low, close)`` so a fixture can
    reach an exit, gap through a stop, or run past a time cap deterministically.
    """
    stamps = pd.date_range(EXPLORE_START, periods=bars, freq="1min", tz="UTC")
    o = np.full(bars, price, dtype=float)
    h = np.full(bars, price + wick, dtype=float)
    low = np.full(bars, price - wick, dtype=float)
    c = np.full(bars, price, dtype=float)
    for index, (bar_o, bar_h, bar_l, bar_c) in (overrides or {}).items():
        o[index], h[index], low[index], c[index] = bar_o, bar_h, bar_l, bar_c
    frame = pd.DataFrame({"time": stamps, "open": o, "high": h, "low": low, "close": c})
    return SimpleNamespace(o=o, h=h, low=low, c=c, t1=rp._ns(frame["time"]))


def with_trigger_frame(frames):
    """Attach the trigger frame `_simulate_exit` reads when trailing is enabled."""
    frames.df_trigger = pd.DataFrame({"close": frames.c})
    return frames


def flat_candles(bars=300, price=100.0, wick=0.02):
    """Raw 1m candles for the CLI path (time/open/high/low/close/volume)."""
    stamps = pd.date_range(EXPLORE_START, periods=bars, freq="1min", tz="UTC")
    return pd.DataFrame(
        {
            "time": stamps,
            "open": price,
            "high": price + wick,
            "low": price - wick,
            "close": price,
            "volume": 10.0,
        }
    )


def signal_row(
    bar_idx,
    *,
    side="BUY",
    entry_price=100.05,
    stop_loss=99.0,
    take_profit=102.0,
    risk_at_fill=1.05,
    signal_price=100.0,
    setup_key="setup-1",
):
    """One accepted-looking cached signal row; the entry is the next bar's open."""
    return {
        "bar_idx": bar_idx,
        "entry_idx": bar_idx + 1,
        "signal_time_ms": 0,
        "side": side,
        "setup_key": setup_key,
        "signal_price": signal_price,
        "suggested_sl": stop_loss,
        "stop_loss": stop_loss,
        "take_profit": take_profit,
        "entry_price": entry_price,
        "risk_at_fill": risk_at_fill,
    }


def signal_table(rows):
    return pd.DataFrame(rows, columns=rp.SIGNAL_COLUMNS)


class SetupTokenTests(unittest.TestCase):
    def test_encoding_is_injective_for_distinct_setups(self):
        first = rp.setup_token(SYMBOL, (SYMBOL, "a", "b"))
        second = rp.setup_token(SYMBOL, (SYMBOL, "a", "c"))
        third = rp.setup_token("XRPUSDT", ("XRPUSDT", "a", "b"))
        self.assertEqual(len({first, second, third}), 3)

    def test_encoding_is_stable_for_the_same_setup(self):
        self.assertEqual(
            rp.setup_token(SYMBOL, (SYMBOL, "a", "b")),
            rp.setup_token(SYMBOL, (SYMBOL, "a", "b")),
        )

    def test_none_parts_remain_distinct_from_string_none(self):
        self.assertNotEqual(
            rp.setup_token(SYMBOL, (SYMBOL, None, "b")),
            rp.setup_token(SYMBOL, (SYMBOL, "None", "b")),
        )


class FingerprintTests(unittest.TestCase):
    def test_fingerprint_is_deterministic(self):
        self.assertEqual(
            rp.param_fingerprint(rp.offline_params()),
            rp.param_fingerprint(rp.offline_params()),
        )

    def test_fingerprint_changes_when_an_economic_parameter_changes(self):
        base = rp.offline_params()
        self.assertNotEqual(
            rp.param_fingerprint(base),
            rp.param_fingerprint(
                rp.offline_params().__class__(
                    **{**asdict(base), "fee_rate": base.fee_rate * 2}
                )
            ),
        )


class CacheContractTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = rp.CACHE_ROOT
        rp.CACHE_ROOT = Path(self._tmp.name)

    def tearDown(self):
        rp.CACHE_ROOT = self._root
        self._tmp.cleanup()

    def _candles(self, bars=600):
        return ramp_candles(bars)

    def test_second_load_reuses_the_parquet_cache(self):
        params = rp.offline_params()
        raw = self._candles()
        first_frames, first = rp.load_signals(SYMBOL, "explore", raw, params, False)
        path = rp.cache_path(SYMBOL, "explore", rp.param_fingerprint(params))
        self.assertTrue(path.exists())
        second_frames, second = rp.load_signals(SYMBOL, "explore", raw, params, False)
        self.assertIsNotNone(first_frames)
        self.assertIsNotNone(second_frames)
        pd.testing.assert_frame_equal(first, second)

    def test_rebuild_rewrites_the_cache(self):
        params = rp.offline_params()
        raw = self._candles()
        rp.load_signals(SYMBOL, "explore", raw, params, False)
        path = rp.cache_path(SYMBOL, "explore", rp.param_fingerprint(params))
        before = path.stat().st_mtime_ns
        rp.load_signals(SYMBOL, "explore", raw, params, True)
        self.assertGreaterEqual(path.stat().st_mtime_ns, before)

    def test_empty_input_produces_no_frames_and_no_rows(self):
        params = rp.offline_params()
        empty = self._candles(bars=0)
        frames, signals = rp.load_signals(SYMBOL, "explore", empty, params, False)
        self.assertIsNone(frames)
        self.assertEqual(len(signals), 0)
        self.assertEqual(list(signals.columns), rp.SIGNAL_COLUMNS)


class ReplayContractTests(unittest.TestCase):
    """The replay must never invent an entry the table does not contain."""

    def test_replay_without_signals_yields_no_trades(self):
        empty = pd.DataFrame(columns=rp.SIGNAL_COLUMNS)
        for variant in ("A0", "A1", "A2"):
            self.assertEqual(
                rp.replay_variant(SYMBOL, None, empty, rp.offline_params(), variant), []
            )


class TradeDumpTests(unittest.TestCase):
    """--dump-trades persists the per-trade operations needed by the horizon study."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = rp.CACHE_ROOT
        rp.CACHE_ROOT = Path(self._tmp.name)

    def tearDown(self):
        rp.CACHE_ROOT = self._root
        self._tmp.cleanup()

    def test_write_trades_persists_one_row_per_trade_with_the_trade_fields(self):
        trades = [sample_trade(1.2, 5), sample_trade(-1.0, 9), sample_trade(0.3, 12)]
        fingerprint = rp.param_fingerprint(rp.offline_params())
        path = rp.write_trades(SYMBOL, "explore", "A1", trades, fingerprint)
        self.assertTrue(path.is_file())
        frame = pd.read_parquet(path)
        self.assertEqual(list(frame.columns), rp.TRADE_COLUMNS)
        for name in REQUIRED_TRADE_COLUMNS:
            self.assertIn(name, frame.columns)
        self.assertEqual(len(frame), len(trades))
        self.assertEqual(frame["bars_held"].tolist(), [5, 9, 12])
        self.assertEqual(frame["net_r"].tolist(), [t.net_r for t in trades])
        self.assertEqual(frame["mfe_r"].tolist(), [t.mfe_r for t in trades])
        self.assertEqual(frame["mae_r"].tolist(), [t.mae_r for t in trades])
        self.assertEqual(frame["risk_pct"].tolist(), [t.risk_pct for t in trades])
        self.assertEqual(frame["exit_reason"].tolist(), [t.exit_reason for t in trades])
        self.assertEqual(frame["symbol"].unique().tolist(), [SYMBOL])

    def test_path_mirrors_the_signal_cache_and_is_keyed_by_the_fingerprint(self):
        path = rp.trades_path(SYMBOL, "explore", "A1", "abc123")
        parts = path.relative_to(rp.CACHE_ROOT).parts
        self.assertEqual(parts[:2], ("trades", f"v{rp.CACHE_VERSION}"))
        self.assertEqual(parts[2:], ("explore", "A1", f"{SYMBOL}-abc123.parquet"))
        signal_parts = (
            rp.cache_path(SYMBOL, "explore", "abc123").relative_to(rp.CACHE_ROOT).parts
        )
        self.assertEqual(parts[1], signal_parts[1])
        self.assertEqual(parts[2], signal_parts[2])
        self.assertNotEqual(path, rp.trades_path(SYMBOL, "explore", "A1", "def456"))

    def test_empty_variant_writes_the_full_schema_with_no_rows(self):
        path = rp.write_trades(SYMBOL, "explore", "A2", [], "abc123")
        frame = pd.read_parquet(path)
        self.assertEqual(len(frame), 0)
        self.assertEqual(list(frame.columns), rp.TRADE_COLUMNS)


class DumpTradesCliTests(unittest.TestCase):
    """The flag adds files only: same replays, same gates, same aggregate JSON."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = rp.CACHE_ROOT
        rp.CACHE_ROOT = Path(self._tmp.name)
        self._raw = ramp_candles()
        self._books = {
            "A0": [sample_trade(1.2, 5), sample_trade(-1.0, 9), sample_trade(0.4, 12)],
            "A1": [sample_trade(0.8, 3), sample_trade(-0.6, 8)],
            "A2": [],
        }

    def tearDown(self):
        rp.CACHE_ROOT = self._root
        self._tmp.cleanup()

    def _invoke(self, argv):
        """Run main() on synthetic candles with a fixed trade stream per variant."""

        def fake_split(symbols, split):
            return {symbol: self._raw.copy() for symbol in symbols}

        def fake_replay(symbol, frames, signals, params, variant):
            return list(self._books[variant])

        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(rp.hb, "load_split", fake_split),
            mock.patch.object(rp, "replay_variant", fake_replay),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = rp.main(list(argv))
        self.assertEqual(code, 0)
        return json.loads(out.getvalue()), out.getvalue()

    def test_default_run_writes_no_trade_dump(self):
        self._invoke(["--symbols", SYMBOL])
        written = list(Path(self._tmp.name).rglob("*.parquet"))
        self.assertTrue(written, "the signal cache still gets written")
        self.assertFalse([path for path in written if "trades" in path.parts])

    def test_flag_writes_one_parquet_per_symbol_and_variant(self):
        report, _ = self._invoke(["--symbols", SYMBOL, "--dump-trades"])
        fingerprint = rp.param_fingerprint(rp.offline_params())
        for variant, trades in self._books.items():
            with self.subTest(variant=variant):
                path = rp.trades_path(SYMBOL, "explore", variant, fingerprint)
                self.assertTrue(path.is_file())
                frame = pd.read_parquet(path)
                self.assertEqual(len(frame), len(trades))
                self.assertEqual(len(frame), report["variants"][variant]["trades"])
                self.assertEqual(list(frame.columns), rp.TRADE_COLUMNS)

    def test_aggregate_report_is_byte_identical_with_and_without_the_flag(self):
        with (
            tempfile.TemporaryDirectory() as plain,
            tempfile.TemporaryDirectory() as dumped,
        ):
            rp.CACHE_ROOT = Path(plain)
            _, without_flag = self._invoke(["--symbols", SYMBOL])
            rp.CACHE_ROOT = Path(dumped)
            _, with_flag = self._invoke(["--symbols", SYMBOL, "--dump-trades"])
        self.assertEqual(without_flag, with_flag)

    def test_unknown_dump_flag_is_rejected_by_the_parser(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            rp.main(["--dump-trade-ops"])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("--dump-trades", err.getvalue())

    def test_aggregate_report_is_unchanged_by_the_exit_study(self):
        _, text = self._invoke(["--symbols", SYMBOL])
        self.assertEqual(
            hashlib.sha256(text.encode()).hexdigest(), AGGREGATE_REPORT_SHA256
        )
        with mock.patch.object(
            rp, "study_symbol", side_effect=AssertionError("study ran")
        ):
            _, again = self._invoke(["--symbols", SYMBOL])
        self.assertEqual(again, text)


class EntryCaptureTests(unittest.TestCase):
    """`collect_entries` is additive: same trades, plus the entry context."""

    def setUp(self):
        self.params = rp.offline_params()
        self.frames = with_trigger_frame(synthetic_frames())

    def test_capture_records_the_context_needed_to_re_simulate_the_entry(self):
        signals = signal_table([signal_row(10)])
        entries = []
        trades = rp.replay_variant(
            SYMBOL, self.frames, signals, self.params, "A0", collect_entries=entries
        )
        self.assertEqual(len(entries), len(trades))
        entry = entries[0]
        self.assertEqual(entry.symbol, SYMBOL)
        self.assertEqual((entry.bar_idx, entry.entry_idx), (10, 11))
        self.assertEqual(entry.side, "BUY")
        self.assertAlmostEqual(entry.entry_price, 100.05)
        self.assertAlmostEqual(entry.stop_loss, 99.0)
        self.assertAlmostEqual(entry.take_profit, 102.0)
        self.assertAlmostEqual(entry.risk_at_fill, 1.05)
        self.assertEqual(entry.signal_time, trades[0].signal_time)
        self.assertEqual(entry.entry_time, trades[0].entry_time)

    def test_omitting_the_capture_parameter_leaves_the_trades_identical(self):
        signals = signal_table([signal_row(10, setup_key="a"), signal_row(20)])
        entries = []
        captured = rp.replay_variant(
            SYMBOL, self.frames, signals, self.params, "A0", collect_entries=entries
        )
        plain = rp.replay_variant(SYMBOL, self.frames, signals, self.params, "A0")
        self.assertEqual([asdict(t) for t in plain], [asdict(t) for t in captured])
        self.assertEqual(len(entries), len(captured))

    def test_entries_rejected_by_occupancy_or_reservation_are_not_captured(self):
        # A0's first entry takes profit at bar 15, so occupancy frees from bar 16.
        frames = with_trigger_frame(
            synthetic_frames(overrides={15: (100.0, 102.5, 99.98, 101.0)})
        )
        signals = signal_table(
            [
                signal_row(10, setup_key="first"),
                signal_row(12, setup_key="blocked-by-occupancy"),
                signal_row(20, setup_key="first"),
            ]
        )
        entries = []
        trades = rp.replay_variant(
            SYMBOL, frames, signals, self.params, "A0", collect_entries=entries
        )
        self.assertEqual(len(trades), 1)
        self.assertEqual([entry.bar_idx for entry in entries], [10])


class ExitPolicyRegistryTests(unittest.TestCase):
    """Exactly the nine registered policies, each changing only what it states."""

    def test_exactly_the_nine_registered_policies_exist(self):
        self.assertEqual(list(rp.EXIT_POLICIES), REGISTERED_POLICIES)

    def test_p0_declares_no_change_against_a0(self):
        base = rp.offline_params()
        policy = rp.EXIT_POLICIES["P0"]
        self.assertIs(policy.params(base), base)
        self.assertEqual(policy.target(100.0, 99.0, 103.0, 1), 103.0)

    def test_time_policies_only_add_the_registered_cap(self):
        base = rp.offline_params()
        for name, cap in TIME_POLICIES.items():
            with self.subTest(policy=name):
                policy = rp.EXIT_POLICIES[name]
                tuned = policy.params(base)
                self.assertEqual(tuned.max_hold_minutes, cap)
                self.assertFalse(tuned.trailing_enabled)
                self.assertIsNone(tuned.breakeven_at_r)
                for name_field in ("tf_trigger", "min_rrr", "tp_min_r", "min_sl_pct"):
                    self.assertEqual(
                        getattr(tuned, name_field), getattr(base, name_field)
                    )
                self.assertGreater(policy.target(100.0, 99.0, 102.0, 1), 1e18)
                self.assertLess(policy.target(100.0, 101.0, 98.0, -1), -1e18)

    def test_target_policies_only_move_the_target(self):
        base = rp.offline_params()
        for name, multiple in TARGET_POLICIES.items():
            with self.subTest(policy=name):
                policy = rp.EXIT_POLICIES[name]
                tuned = policy.params(base)
                self.assertIsNone(tuned.max_hold_minutes)
                self.assertFalse(tuned.trailing_enabled)
                self.assertIsNone(tuned.breakeven_at_r)
                self.assertAlmostEqual(
                    policy.target(100.0, 99.0, 102.0, 1), 100.0 + multiple
                )
                self.assertAlmostEqual(
                    policy.target(100.0, 101.0, 98.0, -1), 100.0 - multiple
                )


class ExitPolicySimulationTests(unittest.TestCase):
    """Each policy enters on A0's accepted entries and simulates exits alone."""

    def setUp(self):
        self.params = rp.offline_params()
        self.frames = with_trigger_frame(synthetic_frames())
        self.signals = signal_table([signal_row(10)])
        self.entries = []
        self.a0 = rp.replay_variant(
            SYMBOL,
            self.frames,
            self.signals,
            self.params,
            "A0",
            collect_entries=self.entries,
        )

    def _simulate(self, name, frames=None, entries=None):
        return rp.simulate_policy(
            SYMBOL,
            frames if frames is not None else self.frames,
            self.params,
            self.entries if entries is None else entries,
            rp.EXIT_POLICIES[name],
        )

    def test_registered_time_policies_close_at_the_cap(self):
        for name, cap in TIME_POLICIES.items():
            with self.subTest(policy=name):
                trades = self._simulate(name)
                self.assertEqual(len(trades), 1)
                self.assertEqual(trades[0].exit_reason, "TIME")
                self.assertEqual(trades[0].bars_held, cap)

    def test_a0_on_the_same_fixture_is_not_time_capped(self):
        self.assertEqual(self.a0[0].exit_reason, "END_OF_DATA")
        self.assertGreater(self.a0[0].bars_held, max(TIME_POLICIES.values()))

    def test_friction_is_charged_on_both_sides(self):
        trade = self._simulate("T15")[0]
        raw_entry = float(self.frames.o[11])
        raw_exit = 100.0
        risk = trade.entry_price - trade.stop_loss
        fill = raw_exit * (1 - hb.SLIPPAGE)
        fees = hb.FEE * (trade.entry_price + fill) / risk
        slippage_cost = ((trade.entry_price - raw_entry) + (raw_exit - fill)) / risk
        self.assertGreater(fees, hb.FEE * trade.entry_price / risk)
        self.assertGreater(fees, hb.FEE * fill / risk)
        self.assertGreater(slippage_cost, 0.0)
        self.assertAlmostEqual(trade.exit_price, fill, places=12)
        self.assertAlmostEqual(trade.gross_r, 0.0, places=12)
        self.assertAlmostEqual(trade.cost_r, fees + slippage_cost, places=12)
        self.assertAlmostEqual(trade.net_r, -(fees + slippage_cost), places=12)

    def test_target_policies_close_at_the_target_when_it_is_reached(self):
        # Rises from bar 12: R1 at bar 13, R2 and R3 at bar 14.
        frames = with_trigger_frame(
            synthetic_frames(
                overrides={
                    12: (100.0, 101.02, 99.98, 101.0),
                    13: (101.0, 102.02, 100.98, 102.0),
                    14: (102.0, 104.02, 101.98, 104.0),
                }
            )
        )
        expected = {
            "R1": (101.1, 13, 1.047619047619),
            "R2": (102.15, 14, 2.047619047619),
            "R3": (103.2, 14, 3.047619047619),
        }
        for name, (target, exit_idx, gross) in expected.items():
            with self.subTest(policy=name):
                trade = self._simulate(name, frames=frames)[0]
                self.assertEqual(trade.exit_reason, "TP")
                self.assertAlmostEqual(
                    trade.exit_price, target * (1 - hb.SLIPPAGE), places=12
                )
                self.assertEqual(trade.bars_held, exit_idx - 11 + 1)
                self.assertAlmostEqual(trade.gross_r, gross, places=12)
                self.assertAlmostEqual(trade.take_profit, target, places=12)

    def test_target_policy_still_closes_at_the_stop_when_it_is_hit_first(self):
        # Bar 13 opens above the stop (no gap fill) and trades through it.
        frames = with_trigger_frame(
            synthetic_frames(overrides={13: (99.05, 99.06, 98.90, 98.95)})
        )
        trade = self._simulate("R2", frames=frames)[0]
        self.assertEqual(trade.exit_reason, "SL")
        self.assertAlmostEqual(trade.exit_price, 99.0 * (1 - hb.SLIPPAGE), places=12)
        self.assertEqual(trade.bars_held, 3)
        self.assertLess(trade.gross_r, 0.0)

    def test_sl_first_holds_when_sl_and_tp_touch_in_the_same_candle(self):
        frames = with_trigger_frame(
            synthetic_frames(overrides={12: (100.0, 104.0, 98.90, 100.0)})
        )
        trade = self._simulate("R1", frames=frames)[0]
        self.assertEqual(trade.exit_reason, "SL")
        self.assertAlmostEqual(trade.exit_price, 99.0 * (1 - hb.SLIPPAGE), places=12)

    def test_a_sell_time_policy_does_not_exit_on_an_unreachable_target(self):
        # `_simulate_exit` reads SELL as low <= tp, so a disabled target must be -inf.
        signals = signal_table(
            [
                signal_row(
                    10,
                    side="SELL",
                    entry_price=99.95,
                    stop_loss=101.0,
                    take_profit=98.0,
                )
            ]
        )
        entries = []
        rp.replay_variant(
            SYMBOL, self.frames, signals, self.params, "A0", collect_entries=entries
        )
        trade = rp.simulate_policy(
            SYMBOL, self.frames, self.params, entries, rp.EXIT_POLICIES["T15"]
        )[0]
        self.assertEqual(trade.exit_reason, "TIME")
        self.assertEqual(trade.bars_held, 15)
        self.assertAlmostEqual(trade.exit_price, 100.05, places=12)
        self.assertAlmostEqual(trade.gross_r, 0.0, places=12)
        self.assertAlmostEqual(trade.net_r, -0.19047619047619047, places=12)

    def test_structural_stop_stays_active_in_every_policy(self):
        frames = with_trigger_frame(
            synthetic_frames(overrides={13: (99.05, 99.06, 98.90, 98.95)})
        )
        for name in REGISTERED_POLICIES:
            with self.subTest(policy=name):
                trade = self._simulate(name, frames=frames)[0]
                self.assertEqual(trade.exit_reason, "SL")
                self.assertAlmostEqual(trade.stop_loss, 99.0, places=12)


class ExitStudyIndependenceTests(unittest.TestCase):
    """Every policy replays A0's fixed entry set with no occupancy interaction."""

    def setUp(self):
        self.params = rp.offline_params()
        # A0's first entry takes profit at bar 15; the second enters at bar 21.
        self.frames = with_trigger_frame(
            synthetic_frames(overrides={15: (100.0, 102.5, 99.98, 101.0)})
        )
        self.signals = signal_table(
            [signal_row(10, setup_key="a"), signal_row(20, setup_key="b")]
        )

    def test_every_policy_keeps_all_a0_accepted_entries(self):
        books = rp.study_symbol(SYMBOL, self.frames, self.signals, self.params)
        self.assertEqual(len(books["A0"]), 2)
        for name in REGISTERED_POLICIES:
            with self.subTest(policy=name):
                self.assertEqual(len(books[name]), 2)
                self.assertEqual(
                    [t.entry_time for t in books[name]],
                    [t.entry_time for t in books["A0"]],
                )

    def test_a_policy_keeps_entries_open_across_another_entries_start(self):
        books = rp.study_symbol(SYMBOL, self.frames, self.signals, self.params)
        slow = books["T240"]
        self.assertEqual(len(slow), 2)
        self.assertEqual(slow[0].bars_held, 240)
        # The first entry is still open 240 bars after bar 11, far past bar 21.
        self.assertGreater(11 + slow[0].bars_held, 21)
        self.assertEqual(slow[1].entry_time, books["A0"][1].entry_time)

    def test_policies_do_not_change_each_other_or_the_captured_entries(self):
        entries = []
        a0 = rp.replay_variant(
            SYMBOL,
            self.frames,
            self.signals,
            self.params,
            "A0",
            collect_entries=entries,
        )
        before = [asdict(entry) for entry in entries]
        signals_before = self.signals.copy(deep=True)
        books = {
            name: rp.simulate_policy(
                SYMBOL, self.frames, self.params, entries, rp.EXIT_POLICIES[name]
            )
            for name in REGISTERED_POLICIES
        }
        self.assertEqual([asdict(entry) for entry in entries], before)
        pd.testing.assert_frame_equal(self.signals, signals_before)
        for name in REGISTERED_POLICIES:
            with self.subTest(policy=name):
                alone = rp.simulate_policy(
                    SYMBOL, self.frames, self.params, entries, rp.EXIT_POLICIES[name]
                )
                self.assertEqual(
                    [asdict(t) for t in alone], [asdict(t) for t in books[name]]
                )
        repeated = rp.study_symbol(SYMBOL, self.frames, self.signals, self.params)
        self.assertEqual([asdict(t) for t in repeated["A0"]], [asdict(t) for t in a0])

    def test_p0_reproduces_a0_trade_by_trade(self):
        books = rp.study_symbol(SYMBOL, self.frames, self.signals, self.params)
        self.assertEqual(len(books["P0"]), len(books["A0"]))
        numeric = (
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
        exact = (
            "symbol",
            "side",
            "signal_time",
            "entry_time",
            "exit_time",
            "exit_reason",
            "bars_held",
        )
        for index, (a0, p0) in enumerate(zip(books["A0"], books["P0"])):
            for name in exact:
                self.assertEqual(
                    getattr(p0, name), getattr(a0, name), f"trade {index} {name}"
                )
            for name in numeric:
                self.assertAlmostEqual(
                    getattr(p0, name),
                    getattr(a0, name),
                    delta=1e-9,
                    msg=f"trade {index} {name}",
                )

    def test_report_pins_per_policy_metrics_and_the_parity_anchor(self):
        books = rp.study_symbol(SYMBOL, self.frames, self.signals, self.params)
        report = rp.study_report(books, "explore")
        self.assertEqual(list(report["policies"]), REGISTERED_POLICIES)
        row = report["policies"]["R2"]
        for key in (
            "trades",
            "win_rate_pct",
            "gross_expectancy_r",
            "cost_expectancy_r",
            "net_expectancy_r",
            "profit_factor",
            "bootstrap_lower_99_17_r",
            "mean_capture_pct",
            "bars_held",
        ):
            self.assertIn(key, row)
        self.assertEqual(row["trades"], 2)
        self.assertEqual(set(row["bars_held"]), {"min", "p25", "median", "p75", "max"})
        anchor = report["parity_p0_vs_a0"]
        self.assertTrue(anchor["parity"])
        self.assertEqual(anchor["trades_a0"], anchor["trades_p0"])
        self.assertEqual(anchor["mismatches"], [])
        self.assertEqual(anchor["tolerance"], 1e-9)

    def test_mean_capture_is_the_raw_move_in_percent_of_price(self):
        frames = with_trigger_frame(
            synthetic_frames(
                overrides={
                    12: (100.0, 101.02, 99.98, 101.0),
                    13: (101.0, 102.02, 100.98, 102.0),
                    14: (102.0, 104.02, 101.98, 104.0),
                }
            )
        )
        books = rp.study_symbol(
            SYMBOL, frames, signal_table([signal_row(10)]), self.params
        )
        report = rp.study_report(books, "explore")
        trade = books["R2"][0]
        raw_entry = float(frames.o[11])
        target = 100.05 + 2.0 * 1.05
        expected = (target - raw_entry) / trade.entry_price * 100.0
        self.assertAlmostEqual(
            report["policies"]["R2"]["mean_capture_pct"], expected, places=12
        )


class ExitStudyCliTests(unittest.TestCase):
    """`--exit-study` prints the per-policy report and reuses the signal cache."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = rp.CACHE_ROOT
        rp.CACHE_ROOT = Path(self._tmp.name)
        self._raw = flat_candles()
        self._signals = signal_table(
            [signal_row(10, setup_key="a"), signal_row(20, setup_key="b")]
        )

    def tearDown(self):
        rp.CACHE_ROOT = self._root
        self._tmp.cleanup()

    def _invoke(self, argv, build=None):
        def fake_split(symbols, split):
            return {symbol: self._raw.copy() for symbol in symbols}

        builder = build or (
            lambda symbol, frames, params: self._signals.copy(deep=True)
        )
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(rp.hb, "load_split", fake_split),
            mock.patch.object(rp, "build_signals", builder),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = rp.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_study_mode_prints_the_per_policy_report(self):
        code, text, _ = self._invoke(["--symbols", SYMBOL, "--exit-study"])
        self.assertEqual(code, 0)
        report = json.loads(text)
        self.assertEqual(list(report["policies"]), REGISTERED_POLICIES)
        self.assertTrue(report["parity_p0_vs_a0"]["parity"])
        self.assertEqual(report["split"], "explore")
        self.assertEqual(report["loaded_symbols"], [SYMBOL])
        # A0's single accepted entry is what all nine policies simulate.
        for name in REGISTERED_POLICIES:
            with self.subTest(policy=name):
                self.assertEqual(report["policies"][name]["trades"], 1)

    def test_study_mode_loads_signals_through_the_existing_cache(self):
        self._invoke(["--symbols", SYMBOL, "--exit-study"])
        path = rp.cache_path(
            SYMBOL, "explore", rp.param_fingerprint(rp.offline_params())
        )
        self.assertTrue(path.is_file())
        calls = mock.Mock(side_effect=AssertionError("rebuilt the signal cache"))
        code, text, _ = self._invoke(["--symbols", SYMBOL, "--exit-study"], build=calls)
        self.assertEqual(code, 0)
        self.assertFalse(calls.called)
        self.assertEqual(list(json.loads(text)["policies"]), REGISTERED_POLICIES)

    def test_the_study_cannot_be_pointed_at_holdout(self):
        err = io.StringIO()
        with (
            mock.patch.object(
                rp.hb, "load_split", side_effect=AssertionError("read holdout")
            ),
            contextlib.redirect_stderr(err),
            self.assertRaises(SystemExit) as caught,
        ):
            rp.main(["--symbols", SYMBOL, "--exit-study", "--split", "holdout"])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("holdout", err.getvalue())
        self.assertNotIn("unrecognized arguments", err.getvalue())

    def test_study_mode_rejects_the_trade_dump_flag(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            rp.main(["--symbols", SYMBOL, "--exit-study", "--dump-trades"])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("--exit-study", err.getvalue())
        self.assertNotIn("unrecognized arguments", err.getvalue())


@unittest.skipUnless(
    os.environ.get("PBOT_PARITY_SLOW") == "1",
    "set PBOT_PARITY_SLOW=1 for the parity gate",
)
class LegacyParityTests(unittest.TestCase):
    """Real gate: the same trades, trade by trade, on one bounded symbol-month."""

    def test_one_symbol_month_matches_legacy_engine(self):
        if not LEGACY_MONTH.exists():
            self.skipTest(f"missing fixture {LEGACY_MONTH}")
        from tools import stop_cost_backtest as sc

        raw = pd.read_csv(LEGACY_MONTH)
        new_books = rp.run_symbol(SYMBOL, raw, "explore", rebuild=True)
        legacy_books = sc.backtest_symbol(SYMBOL, raw)
        for variant in ("A0", "A1", "A2"):
            new = new_books[variant]
            old = legacy_books[variant]
            self.assertEqual(len(new), len(old), f"{variant} trade count")
            for index, (a, b) in enumerate(zip(new, old)):
                self.assertEqual(asdict(a), asdict(b), f"{variant} trade {index}")


if __name__ == "__main__":
    unittest.main()
