"""Public, synthetic checks for the frozen EMA/candle registration (no market I/O)."""

import contextlib
import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from tools import hypothesis_backtest as hb


def candles(n, price=100.0):
    return pd.DataFrame(
        {
            "time": pd.date_range("2026-03-01", periods=n, freq="1min", tz="UTC"),
            "open": price,
            "high": price + 0.01,
            "low": price - 0.01,
            "close": price,
            "volume": 1.0,
        }
    )


def h1_fixture(side="SELL", outcome="TIME"):
    df = candles(160)
    price = 110.0 if side == "SELL" else 90.0
    df.loc[95:, ["open", "close"]] = price
    df.loc[95:, "high"] = price + 0.01
    df.loc[95:, "low"] = price - 0.01
    if outcome == "TP":
        df.loc[102, "low" if side == "SELL" else "high"] = 100.0
    elif outcome == "SL":
        df.loc[102, "high" if side == "SELL" else "low"] = (
            130.0 if side == "SELL" else 70.0
        )
    elif outcome == "BOTH":
        df.loc[102, ["high", "low"]] = [130.0, 70.0]
    return df


def h2_fixture(open_price=101.0, outcome="TIME"):
    df = candles(120)
    df.loc[0, ["high", "low"]] = [110.0, 90.0]
    df.loc[60:, ["open", "close"]] = open_price
    df.loc[60:, "high"] = open_price + 0.01
    df.loc[60:, "low"] = open_price - 0.01
    if outcome in {"TP", "BOTH"}:
        df.loc[61, "high" if open_price > 100 else "low"] = (
            110.0 if open_price > 100 else 90.0
        )
    if outcome in {"SL", "BOTH"}:
        df.loc[61, "low" if open_price > 100 else "high"] = (
            90.0 if open_price > 100 else 110.0
        )
    return df


class HypothesisExecutionTest(unittest.TestCase):
    def test_h1_signal_entry_geometry_tp_sl_timeout_and_costs(self):
        for side in ("BUY", "SELL"):
            for outcome in ("TP", "SL", "TIME"):
                with self.subTest(side=side, outcome=outcome):
                    df = h1_fixture(side, outcome)
                    trades, baseline = hb.backtest_symbol("BTCUSDT", df, "H1")
                    self.assertEqual((len(trades), len(baseline)), (1, 1))
                    trade = trades[0]
                    direction = 1 if side == "BUY" else -1
                    expected_entry = df.loc[100, "open"] * (1 + direction * 0.0005)
                    ema = df["close"].iloc[4::5].ewm(span=20, adjust=False).mean()
                    self.assertEqual(trade.side, side)
                    self.assertEqual(trade.signal_time, str(df.loc[95, "time"]))
                    self.assertEqual(trade.entry_time, str(df.loc[100, "time"]))
                    self.assertAlmostEqual(trade.entry_price, expected_entry)
                    self.assertAlmostEqual(trade.take_profit, ema.iloc[19])
                    risk = abs(expected_entry - trade.take_profit)
                    self.assertAlmostEqual(
                        trade.stop_loss, expected_entry - direction * risk
                    )
                    self.assertEqual(trade.exit_reason, outcome)
                    if outcome == "TIME":
                        raw_exit = df.loc[159, "close"]
                        self.assertEqual(
                            trade.exit_time,
                            str(df.loc[159, "time"] + pd.Timedelta(minutes=1)),
                        )
                        self.assertEqual(trade.bars_held, 60)
                    else:
                        raw_exit = (
                            trade.take_profit if outcome == "TP" else trade.stop_loss
                        )
                        self.assertEqual(trade.exit_time, str(df.loc[102, "time"]))
                        self.assertEqual(trade.bars_held, 3)
                    self.assertAlmostEqual(
                        trade.exit_price, raw_exit * (1 - direction * 0.0005)
                    )
                    self.assertAlmostEqual(
                        trade.gross_r,
                        direction * (raw_exit - df.loc[100, "open"]) / risk,
                    )
                    self.assertAlmostEqual(
                        trade.cost_r,
                        0.0005 * (expected_entry + trade.exit_price) / risk
                        + 0.0005 * (df.loc[100, "open"] + raw_exit) / risk,
                    )
                    self.assertAlmostEqual(trade.net_r, trade.gross_r - trade.cost_r)

    def test_h1_skip_small_distance_or_wrong_side_of_ema(self):
        for entry in (101.1, 99.0):
            df = h1_fixture()
            df.loc[100, "open"] = entry
            trades, baseline = hb.backtest_symbol("BTCUSDT", df, "H1")
            self.assertEqual((trades, baseline), ([], []))

    def test_h1_requires_twenty_closed_bars_and_a_full_timeout(self):
        df = h1_fixture()
        self.assertEqual(hb.backtest_symbol("BTCUSDT", df.iloc[:99], "H1"), ([], []))
        self.assertEqual(hb.backtest_symbol("BTCUSDT", df.iloc[:159], "H1"), ([], []))

    def test_h2_buy_sell_tp_sl_and_timeout(self):
        for price, side in ((101.0, "BUY"), (99.0, "SELL")):
            for outcome in ("TP", "SL", "TIME"):
                with self.subTest(price=price, outcome=outcome):
                    df = h2_fixture(price, outcome)
                    trades, baseline = hb.backtest_symbol("BTCUSDT", df, "H2")
                    self.assertEqual((len(trades), len(baseline)), (1, 1))
                    trade = trades[0]
                    direction = 1 if side == "BUY" else -1
                    self.assertEqual(trade.side, side)
                    self.assertEqual(trade.entry_time, str(df.loc[60, "time"]))
                    self.assertAlmostEqual(
                        trade.entry_price, price * (1 + direction * 0.0005)
                    )
                    self.assertEqual(
                        trade.take_profit,
                        110.0 if side == "BUY" else 90.0,
                    )
                    self.assertEqual(trade.stop_loss, 90.0 if side == "BUY" else 110.0)
                    self.assertEqual(trade.exit_reason, outcome)
                    self.assertEqual(trade.bars_held, 60 if outcome == "TIME" else 2)
                    raw_exit = (
                        price
                        if outcome == "TIME"
                        else (trade.take_profit if outcome == "TP" else trade.stop_loss)
                    )
                    self.assertAlmostEqual(
                        trade.exit_price, raw_exit * (1 - direction * 0.0005)
                    )
                    risk = abs(trade.entry_price - trade.stop_loss)
                    self.assertAlmostEqual(
                        trade.cost_r,
                        0.0005 * (trade.entry_price + trade.exit_price) / risk
                        + direction
                        * (trade.entry_price - price + raw_exit - trade.exit_price)
                        / risk,
                    )
                    self.assertAlmostEqual(
                        trade.net_r,
                        direction * (trade.exit_price - trade.entry_price) / risk
                        - 0.0005 * (trade.entry_price + trade.exit_price) / risk,
                    )
                    if outcome == "TIME":
                        self.assertEqual(trade.gross_r, 0.0)
                        self.assertAlmostEqual(trade.net_r, -trade.cost_r)

    def test_h2_equal_mid_and_at_or_beyond_levels_or_slipped_beyond(self):
        for price in (100.0, 110.0, 90.0, 111.0, 89.0, 109.99, 90.01):
            with self.subTest(price=price):
                self.assertEqual(
                    hb.backtest_symbol("BTCUSDT", h2_fixture(price), "H2"), ([], [])
                )

    def test_sl_first_when_both_levels_touched(self):
        for hypothesis, fixture in (("H1", h1_fixture), ("H2", h2_fixture)):
            trades, _ = hb.backtest_symbol(
                "BTCUSDT",
                fixture(outcome="BOTH"),
                hypothesis,
            )
            self.assertEqual(trades[0].exit_reason, "SL")
            self.assertLess(trades[0].net_r, -1.0)

    def test_gap_through_sl_uses_worse_open(self):
        df = h2_fixture(outcome="SL")
        df.loc[61, ["open", "high", "low", "close"]] = [80.0, 81.0, 79.0, 80.0]
        trades, _ = hb.backtest_symbol("BTCUSDT", df, "H2")
        self.assertEqual(trades[0].exit_reason, "SL")
        self.assertAlmostEqual(trades[0].exit_price, 80.0 * 0.9995)

    def test_future_changes_do_not_change_past_signals_or_entries(self):
        for hypothesis, original in (("H1", h1_fixture()), ("H2", h2_fixture())):
            entry_idx = 100 if hypothesis == "H1" else 60
            altered = original.copy()
            altered.loc[entry_idx:, ["high", "low", "close"]] *= 1.5
            altered.loc[entry_idx + 1 :, "open"] *= 1.5
            a, _ = hb.backtest_symbol("BTCUSDT", original, hypothesis)
            b, _ = hb.backtest_symbol("BTCUSDT", altered, hypothesis)
            self.assertTrue(a)
            self.assertEqual(
                [
                    (
                        t.signal_time,
                        t.side,
                        t.entry_time,
                        t.entry_price,
                        t.stop_loss,
                        t.take_profit,
                    )
                    for t in a
                ],
                [
                    (
                        t.signal_time,
                        t.side,
                        t.entry_time,
                        t.entry_price,
                        t.stop_loss,
                        t.take_profit,
                    )
                    for t in b
                ],
            )

    def test_baseline_coin_never_changes_the_hypothesis_sample(self):
        steps = np.random.default_rng(7).normal(0, 0.002, 3 * 24 * 60)
        close = 100.0 * np.exp(np.cumsum(steps))
        df = pd.DataFrame(
            {
                "time": pd.date_range(
                    "2026-03-01", periods=len(close), freq="1min", tz="UTC"
                ),
                "open": np.r_[100.0, close[:-1]],
                "high": np.maximum(np.r_[100.0, close[:-1]], close) * 1.001,
                "low": np.minimum(np.r_[100.0, close[:-1]], close) * 0.999,
                "close": close,
                "volume": 1.0,
            }
        )
        for hypothesis in ("H1", "H2"):
            samples = [
                hb.backtest_symbol(
                    "BTCUSDT", df, hypothesis, np.random.default_rng(seed)
                )[0]
                for seed in range(6)
            ]
            self.assertTrue(samples[0], hypothesis)
            for sample in samples[1:]:
                self.assertEqual(sample, samples[0], hypothesis)
            actual, baseline = hb.backtest_symbol("BTCUSDT", df, hypothesis)
            if hypothesis == "H1":
                self.assertTrue(
                    any(
                        b.entry_time < a.exit_time
                        for a, b in zip(baseline, baseline[1:])
                    )
                )
            report = hb.summarize_hypothesis(actual, baseline, None, "explore")
            self.assertEqual(report["baseline_kind"], "paired_counterfactual")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                hb.print_report(
                    {"split": "explore", "hypotheses": {hypothesis: report}}
                )
            self.assertIn("baseline_kind=paired_counterfactual", out.getvalue())

    def test_baseline_seed_same_events_geometry_and_determinism(self):
        df = candles(12 * 60, 101.0)
        for i in range(0, len(df), 60):
            df.loc[i + 1, ["high", "low"]] = [110.0, 90.0]
        actual, baseline = hb.backtest_symbol("BTCUSDT", df, "H2")
        self.assertEqual((actual, baseline), hb.backtest_symbol("BTCUSDT", df, "H2"))
        self.assertGreater(len(actual), 5)
        expected = np.random.default_rng(20261103).integers(0, 2, len(actual))
        self.assertEqual(
            [t.side for t in baseline], ["BUY" if x else "SELL" for x in expected]
        )
        for a, b in zip(actual, baseline):
            self.assertEqual(
                (a.signal_time, a.entry_time),
                (b.signal_time, b.entry_time),
            )
            self.assertAlmostEqual(
                abs(a.entry_price - a.stop_loss), abs(b.entry_price - b.stop_loss)
            )
            self.assertAlmostEqual(
                abs(a.take_profit - a.entry_price), abs(b.take_profit - b.entry_price)
            )
        for series in (actual, baseline):
            for a, b in zip(series, series[1:]):
                self.assertGreaterEqual(
                    pd.Timestamp(b.entry_time), pd.Timestamp(a.exit_time)
                )


class ParallelExecutionTest(unittest.TestCase):
    def test_workers_preserve_legacy_trades_summary_and_json(self):
        # Unequal event counts exercise the shared coin stream across symbols.
        datasets = {}
        for i, symbol in enumerate(hb.SYMBOLS[:3]):
            rng = np.random.default_rng(i + 7)
            close = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, 1440 + i * 60)))
            open_ = np.r_[100.0, close[:-1]]
            datasets[symbol] = pd.DataFrame(
                {
                    "time": pd.date_range(
                        "2025-05-01", periods=len(close), freq="1min", tz="UTC"
                    ),
                    "open": open_,
                    "high": np.maximum(open_, close) * 1.001,
                    "low": np.minimum(open_, close) * 0.999,
                    "close": close,
                    "volume": 1.0,
                }
            )
        legacy = {}
        for hypothesis in ("H1", "H2"):
            rng = np.random.default_rng(hb.SEED)
            actual, baseline = [], []
            for symbol, frame in datasets.items():
                a, b = hb.backtest_symbol(symbol, frame, hypothesis, rng)
                self.assertTrue(a, (symbol, hypothesis))
                actual.extend(a)
                baseline.extend(b)
            legacy[hypothesis] = (
                hb.select_split(actual, "explore"),
                hb.select_split(baseline, "explore"),
            )
        # Deliberately scramble dataset insertion order.
        datasets = dict(reversed(list(datasets.items())))
        self.assertEqual(hb._run(datasets, "explore"), legacy)
        for workers in (1, 3):
            self.assertEqual(hb._run(datasets, "explore", workers=workers), legacy)
        outputs = []
        for options in ([], ["--workers", "1"], ["--workers", "3"]):
            out, err = io.StringIO(), io.StringIO()
            with (
                mock.patch.object(hb, "load_split", return_value=datasets) as load,
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                code = hb.main(["--json", "--symbols", *reversed(datasets), *options])
            self.assertEqual(code, 0)
            self.assertEqual(err.getvalue(), "")
            load.assert_called_once_with(list(hb.SYMBOLS[:3]), "explore")
            outputs.append(out.getvalue())
        self.assertEqual(outputs, [outputs[0]] * 3)
        report = json.loads(outputs[0])
        self.assertEqual(
            report["hypotheses"],
            {
                h: hb.summarize_hypothesis(*rows, None, "explore")
                for h, rows in legacy.items()
            },
        )

    def test_workers_help_and_nonpositive_rejected_before_loading(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as raised:
            hb.main(["--help"])
        self.assertEqual(raised.exception.code, 0)
        self.assertIn("--workers", out.getvalue())
        self.assertIn("default: 1", out.getvalue())
        self.assertIn("at most 4", out.getvalue())
        for value in ("0", "-1", "invalid"):
            out, err = io.StringIO(), io.StringIO()
            with (
                mock.patch.object(hb, "load_split") as load,
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
                self.assertRaises(SystemExit) as raised,
            ):
                hb.main(["--workers", value])
            self.assertEqual(raised.exception.code, 2)
            self.assertEqual(out.getvalue(), "")
            self.assertIn("argument --workers:", err.getvalue())
            load.assert_not_called()


class ReportAndSafetyTest(unittest.TestCase):
    def test_bootstrap_exact_seed_resamples_and_lower_tail(self):
        net = np.array([-1.0, 0.5, 2.0])
        expected = np.quantile(
            np.random.default_rng(20261103).choice(net, (10000, 3)).mean(axis=1),
            0.025,
        )
        self.assertEqual(hb.bootstrap_lower(net), expected)
        self.assertIsNone(hb.bootstrap_lower(np.array([])))

    def test_registered_gate_uses_unrounded_values_and_missing_symbols_fail(self):
        trade = hb.backtest_symbol("BTCUSDT", h1_fixture(outcome="TP"), "H1")[0][0]
        rows = [
            replace(trade, symbol=s, net_r=0.00001)
            for s in hb.SYMBOLS
            for _ in range(13)
        ]
        baseline = [replace(t, net_r=0.0) for t in rows]
        report = hb.summarize_hypothesis(rows, baseline, rows, "validate")
        self.assertEqual(report["trades"], 104)
        self.assertEqual(report["same_sign_symbols"], 8)
        self.assertEqual(report["criteria"], {str(i): "PASS" for i in range(1, 6)})
        self.assertEqual(report["verdict"], "PASS")
        subset = hb.summarize_hypothesis(
            rows[:78] * 2, baseline[:78] * 2, rows, "validate"
        )
        self.assertTrue(all(value == "PASS" for value in subset["criteria"].values()))
        self.assertEqual(subset["verdict"], "DIAGNOSTIC")
        missing = hb.summarize_hypothesis(rows[:13], baseline[:13], rows, "validate")
        self.assertEqual(missing["criteria"]["1"], "FAIL")
        self.assertEqual(missing["criteria"]["4"], "FAIL")
        negative = [replace(t, net_r=-0.1) for t in rows]
        failed = hb.summarize_hypothesis(negative, baseline, rows, "validate")
        self.assertEqual(failed["criteria"]["2"], "FAIL")
        self.assertEqual(failed["criteria"]["3"], "FAIL")
        self.assertEqual(failed["criteria"]["5"], "FAIL")
        self.assertEqual(failed["verdict"], "FAIL")

    def test_holdout_refused_before_any_data_read(self):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(hb, "load_split") as load,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            with self.assertRaises(SystemExit) as raised:
                hb.main(["--split", "holdout"])
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertTrue(
            err.getvalue().endswith(
                "error: holdout requires --confirm-holdout; it is single-use\n"
            )
        )
        load.assert_not_called()

    def test_subset_holdout_refused_before_any_data_read(self):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(hb, "load_split") as load,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = hb.main(
                [
                    "--split",
                    "holdout",
                    "--confirm-holdout",
                    "--symbols",
                    *hb.SYMBOLS[:6],
                ]
            )
        self.assertEqual(code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(
            err.getvalue(), "error: holdout requires all eight registered symbols\n"
        )
        load.assert_not_called()

    def test_holdout_requires_complete_loaded_universe_before_simulation(self):
        warning = "WARNING: Holdout is single-use; run exactly once, only by explicit decision.\n"
        symbols = list(hb.SYMBOLS)
        prior = {h: ([], []) for h in ("H1", "H2")}
        for workers in (1, 3):
            for missing in (("BNBUSDT", "XRPUSDT"), ()):
                with self.subTest(workers=workers, missing=missing):
                    datasets = dict.fromkeys(s for s in symbols if s not in missing)
                    out, err = io.StringIO(), io.StringIO()
                    with (
                        mock.patch.object(
                            hb, "load_split", side_effect=[{}, {}, datasets]
                        ) as load,
                        mock.patch.object(hb, "_run", return_value=prior) as run,
                        mock.patch.object(
                            hb, "summarize_hypothesis", return_value={"verdict": "PASS"}
                        ) as summarize,
                        contextlib.redirect_stdout(out),
                        contextlib.redirect_stderr(err),
                    ):
                        code = hb.main(
                            [
                                "--split",
                                "holdout",
                                "--confirm-holdout",
                                "--json",
                                "--workers",
                                str(workers),
                            ]
                        )
                    self.assertEqual(
                        load.call_args_list,
                        [mock.call(symbols, split) for split in hb.SPLITS],
                    )
                    self.assertEqual(
                        run.call_args_list[:2],
                        [
                            mock.call({}, split, workers)
                            for split in ("explore", "validate")
                        ],
                    )
                    if missing:
                        self.assertEqual(code, 2)
                        self.assertEqual(out.getvalue(), "")
                        self.assertEqual(
                            err.getvalue(),
                            warning
                            + "error: Missing registered holdout symbols: BNBUSDT, XRPUSDT\n",
                        )
                        self.assertEqual(run.call_count, 2)
                        self.assertEqual(summarize.call_count, 2)  # Eligibility only.
                    else:
                        self.assertEqual(code, 0)
                        self.assertEqual(err.getvalue(), warning)
                        run.assert_called_with(
                            datasets, "holdout", workers, hypotheses=["H1", "H2"]
                        )
                        self.assertEqual(summarize.call_count, 4)
                        self.assertEqual(
                            json.loads(out.getvalue()),
                            {
                                "split": "holdout",
                                "symbols": symbols,
                                "seed": hb.SEED,
                                "hypotheses": {h: {"verdict": "PASS"} for h in prior},
                            },
                        )

    def test_read_only_loader_rejects_missing_months_without_creating_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, "Missing registered data"):
                hb.load_split(["BTCUSDT"], "explore", root)
            self.assertEqual(list(root.iterdir()), [])

    def test_split_is_calendar_based_not_seventy_thirty(self):
        trade = hb.backtest_symbol("BTCUSDT", h1_fixture(outcome="TP"), "H1")[0][0]
        rows = [
            replace(trade, entry_time=t)
            for t in (
                "2026-02-28 23:00:00+00:00",
                "2026-03-01 00:00:00+00:00",
                "2026-07-01 00:00:00+00:00",
            )
        ]
        self.assertEqual(hb.select_split(rows, "validate"), rows[1:2])

    def test_cli_explore_json_preserves_no_holdout_access(self):
        source = h2_fixture()
        source["time"] = pd.date_range(
            "2025-05-01", periods=len(source), freq="1min", tz="UTC"
        )
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(
                hb, "load_split", return_value={"BTCUSDT": source}
            ) as load,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = hb.main(["--symbols", "BTCUSDT", "--split", "explore", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(load.call_args_list, [mock.call(["BTCUSDT"], "explore")])
        report = json.loads(out.getvalue())
        self.assertEqual(set(report["hypotheses"]), {"H1", "H2"})
        self.assertEqual(report["split"], "explore")
        self.assertEqual(report["hypotheses"]["H2"]["trades"], 1)


if __name__ == "__main__":
    unittest.main()
