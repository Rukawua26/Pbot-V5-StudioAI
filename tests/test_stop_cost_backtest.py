"""Synthetic public-interface tests for the frozen stop/cost registration."""

import contextlib
import io
import json
import unittest
from dataclasses import replace
from unittest import mock

import numpy as np
import pandas as pd

from core.strategy.triple_tf.pipeline import TTFDecision
from tools import hypothesis_backtest as hb
from tools import stop_cost_backtest as sc
from tools import ttf_backtest as ttf
from tools.stop_cost_backtest import backtest_symbol as run_stop_symbol


def parallel_fixture_symbol(symbol, frame, variants=None):
    """Picklable worker fixture: only replace signal discovery, not simulation."""
    distance = 1.0 + hb.SYMBOLS.index(symbol) * 0.3
    decision = TTFDecision(
        side="BUY", entry_price=100, suggested_sl=100 - distance, setup_key=(symbol,)
    )
    with mock.patch.object(ttf, "evaluate_ttf_signal", return_value=decision):
        return run_stop_symbol(symbol, frame, variants)


def candles():
    return pd.DataFrame(
        {
            "time": pd.date_range(
                "2026-03-01 05:00", periods=3010, freq="1min", tz="UTC"
            ),
            "open": 100.0,
            "high": 100.01,
            "low": 99.99,
            "close": 100.0,
            "volume": 1.0,
        }
    )


def simulate(frame=None, side="BUY", structural_distance=2.0, variants=None):
    direction = 1 if side == "BUY" else -1
    decision = TTFDecision(
        side=side,
        entry_price=100.0,
        suggested_sl=100.0 - direction * structural_distance,
        setup_key=("synthetic",),
    )
    with mock.patch.object(ttf, "evaluate_ttf_signal", return_value=decision):
        return sc.backtest_symbol(
            "BTCUSDT", candles() if frame is None else frame, variants
        )


class StopExecutionTest(unittest.TestCase):
    def test_hard_stop_closer_or_structural_stop_preserved_and_effective_r(self):
        for side in ("BUY", "SELL"):
            direction = 1 if side == "BUY" else -1
            for distance in (0.2, 2.0):
                with self.subTest(side=side, distance=distance):
                    books = simulate(side=side, structural_distance=distance)
                    for variant, cap in (
                        ("A0", None),
                        ("A1", 0.005),
                        ("A2", 0.01),
                    ):
                        self.assertEqual(len(books[variant]), 1)
                        trade = books[variant][0]
                        entry = 100 * (1 + direction * hb.SLIPPAGE)
                        structural = 100 - direction * distance
                        risk = abs(entry - structural)
                        if cap is not None:
                            risk = min(risk, entry * cap)
                        self.assertAlmostEqual(
                            trade.stop_loss, entry - direction * risk
                        )
                        self.assertAlmostEqual(trade.risk_pct, risk / entry * 100)
                        self.assertEqual(trade.gross_r, 0)
                        exit_fill = 100 * (1 - direction * hb.SLIPPAGE)
                        cost = (hb.FEE * (entry + exit_fill) + 0.1) / risk
                        self.assertAlmostEqual(trade.cost_r, cost)
                        self.assertAlmostEqual(trade.net_r, -cost)
                        self.assertEqual(trade.exit_reason, "END_OF_DATA")
                    self.assertEqual(
                        books["A0"][0].take_profit, books["A1"][0].take_profit
                    )
                    self.assertEqual(
                        books["A0"][0].take_profit, books["A2"][0].take_profit
                    )

    def test_sl_first_gap_and_tp_have_registered_per_side_costs(self):
        for outcome in ("SL", "GAP", "TP", "BOTH"):
            df = candles()
            if outcome in {"SL", "BOTH"}:
                df.loc[3001, "low"] = 97
            if outcome in {"TP", "BOTH"}:
                df.loc[3001, "high"] = 110
            if outcome == "GAP":
                df.loc[3001, ["open", "high", "low", "close"]] = [97, 98, 96, 97]
            for trade in (book[0] for book in simulate(df).values()):
                raw_exit = (
                    97
                    if outcome == "GAP"
                    else (trade.take_profit if outcome == "TP" else trade.stop_loss)
                )
                reason = "TP" if outcome == "TP" else "SL"
                self.assertEqual(trade.exit_reason, reason)
                risk = abs(trade.entry_price - trade.stop_loss)
                exit_fill = raw_exit * (1 - hb.SLIPPAGE)
                self.assertAlmostEqual(trade.exit_price, exit_fill)
                self.assertAlmostEqual(trade.gross_r, (raw_exit - 100) / risk)
                self.assertAlmostEqual(
                    trade.net_r,
                    (
                        trade.exit_price
                        - trade.entry_price
                        - hb.FEE * (trade.entry_price + trade.exit_price)
                    )
                    / risk,
                )

    def test_a0_preserves_ttf_signals_levels_exits_and_module_globals(self):
        decision = TTFDecision(
            side="BUY", entry_price=100, suggested_sl=98, setup_key=(1,)
        )
        original_exit = ttf._simulate_exit
        with mock.patch.object(ttf, "evaluate_ttf_signal", return_value=decision):
            expected = ttf.backtest_symbol("BTCUSDT", candles(), sc.OfflineParams())
            actual = sc.backtest_symbol("BTCUSDT", candles())["A0"]
        self.assertIs(ttf._simulate_exit, original_exit)
        for field in (
            "signal_time",
            "entry_time",
            "exit_time",
            "side",
            "entry_price",
            "stop_loss",
            "take_profit",
            "exit_price",
            "exit_reason",
            "bars_held",
        ):
            value = getattr(actual[0], field)
            self.assertEqual(value, getattr(expected[0], field), field)

    def test_selected_variant_preserves_its_full_run_and_skips_other_simulations(self):
        expected = simulate()["A1"]
        original = ttf._simulate_exit
        with mock.patch.object(ttf, "_simulate_exit", wraps=original) as exit_call:
            selected = simulate(variants=["A1"])
        self.assertEqual(selected, {"A1": expected})
        self.assertEqual(exit_call.call_count, 1)

    def test_offline_defaults_do_not_import_runtime_config(self):
        import builtins

        original = builtins.__import__

        def guarded(name, *args, **kwargs):
            if name in {"config", "core.config"}:
                self.fail("offline tool imported runtime config")
            return original(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=guarded):
            simulate()


class ParallelExecutionTest(unittest.TestCase):
    def test_workers_preserve_legacy_trades_summary_and_json(self):
        symbols = list(hb.SYMBOLS[:3])

        def load(symbols, split):
            result = {}
            for i, symbol in enumerate(symbols):
                frame = candles()
                frame["time"] += pd.Timestamp(
                    hb.SPLITS[split][0], tz="UTC"
                ) - pd.Timestamp(hb.SPLITS["validate"][0], tz="UTC")
                frame.loc[3001, ["high", "low"]] = [101 + i, 99 - i]
                result[symbol] = frame
            return result

        datasets = load(symbols, "validate")
        legacy = {v: [] for v in sc.VARIANTS}
        for symbol in symbols:
            current = parallel_fixture_symbol(symbol, datasets[symbol])
            for variant in legacy:
                self.assertTrue(current[variant])
                legacy[variant].extend(hb.select_split(current[variant], "validate"))
        with (
            mock.patch.object(hb, "load_split", side_effect=load),
            mock.patch.object(sc, "backtest_symbol", new=parallel_fixture_symbol),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(sc._run(symbols, "validate"), (legacy, symbols))
            for workers in (1, 3):
                self.assertEqual(
                    sc._run(symbols, "validate", workers=workers), (legacy, symbols)
                )
            outputs, errors = [], []
            for options in ([], ["--workers", "1"], ["--workers", "3"]):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = sc.main(
                        [
                            "--split",
                            "validate",
                            "--json",
                            "--symbols",
                            *reversed(symbols),
                            *options,
                        ]
                    )
                self.assertEqual(code, 0)
                outputs.append(out.getvalue())
                errors.append(err.getvalue())
        self.assertEqual(outputs, [outputs[0]] * 3)
        self.assertEqual(errors, [errors[0]] * 3)
        report = json.loads(outputs[0])
        expected = sc.build_report(legacy, None, "validate", symbols)
        # Explore's sign evidence is checked through the identical full CLI JSON.
        for variant, row in report["variants"].items():
            self.assertEqual(row["trades"], expected["variants"][variant]["trades"])
        self.assertEqual(report["loaded_symbols"], symbols)

    def test_workers_help_and_nonpositive_rejected_before_loading(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as raised:
            sc.main(["--help"])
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
                sc.main(["--workers", value])
            self.assertEqual(raised.exception.code, 2)
            self.assertEqual(out.getvalue(), "")
            self.assertIn("argument --workers:", err.getvalue())
            load.assert_not_called()


class ReportSafetyTest(unittest.TestCase):
    def setUp(self):
        self.trade = simulate()["A0"][0]

    def books(self, value=0.1):
        rows = [
            replace(self.trade, symbol=s, net_r=value, gross_r=value + 0.1)
            for s in hb.SYMBOLS
            for _ in range(13)
        ]
        return {v: rows for v in sc.VARIANTS}

    def test_bootstrap_quantiles_exact_seed_and_paired_difference(self):
        a1 = [
            replace(self.trade, signal_time=str(i), net_r=x)
            for i, x in enumerate((-1, 0.5, 2))
        ]
        deltas = (0.2, -0.3, 0.7)
        a2 = [replace(t, net_r=t.net_r + d) for t, d in zip(a1, deltas)]
        pair = sc.paired_difference(a1, list(reversed(a2)))
        differences = np.array([b.net_r - a.net_r for a, b in zip(a1, a2)])
        rng = np.random.default_rng(20261103)
        means = rng.choice(differences, (10000, 3)).mean(axis=1)
        self.assertEqual(pair["events"], 3)
        self.assertEqual(pair["expectancy_r"], float(differences.mean()))
        expected = float(np.quantile(means, 0.025))
        self.assertEqual(pair["bootstrap_lower_97_5_r"], expected)
        self.assertEqual(pair, sc.paired_difference(a1, a2))
        self.assertEqual(
            sc.bootstrap_lower(differences, 0.0083), float(np.quantile(means, 0.0083))
        )
        unmatched = replace(a2[0], signal_time="unmatched")
        self.assertEqual(sc.paired_difference(a1, [unmatched])["events"], 0)

    def test_promotion_gate_positive_negative_zero_and_subset_diagnostic(self):
        books = self.books()
        report = sc.build_report(books, books, "validate", hb.SYMBOLS)
        self.assertEqual(report["gross_edge_gate"], "PASS")
        for row in report["variants"].values():
            self.assertEqual(row["verdict"], "ELIGIBLE_FOR_HOLDOUT")
            self.assertTrue(all(row["criteria"].values()))
            self.assertEqual(row["same_sign_symbols"], 8)
            self.assertEqual(row["win_rate_pct"], 100.0)
            self.assertEqual(row["stop_distance_pct"]["median"], self.trade.risk_pct)
        subset = {v: rows[:78] * 2 for v, rows in books.items()}
        diagnostic = sc.build_report(subset, books, "validate", hb.SYMBOLS[:6])
        self.assertEqual(diagnostic["gross_edge_gate"], "DIAGNOSTIC")
        self.assertTrue(
            all(r["verdict"] == "DIAGNOSTIC" for r in diagnostic["variants"].values())
        )
        for value in (-0.1, 0.0):
            rejected = self.books(value)
            rejected["A0"] = [replace(t, gross_r=value) for t in rejected["A0"]]
            result = sc.build_report(rejected, books, "validate", hb.SYMBOLS)
            self.assertEqual(result["gross_edge_gate"], "FAIL_NO_SHADOW_CHANGE")
            self.assertTrue(
                all(r["verdict"] == "REJECTED" for r in result["variants"].values())
            )

    def test_explore_diagnostic_and_missing_explore_or_small_sample_rejected(self):
        books = self.books()
        self.assertEqual(
            sc.build_report(books, None, "explore", hb.SYMBOLS)["gross_edge_gate"],
            "DIAGNOSTIC",
        )
        report = sc.build_report(books, None, "validate", hb.SYMBOLS)
        self.assertTrue(
            all(
                not r["criteria"]["same_sign_explore"]
                for r in report["variants"].values()
            )
        )
        small = {v: rows[:8] for v, rows in books.items()}
        self.assertTrue(
            all(
                not r["criteria"]["trades_ge_100"]
                for r in sc.build_report(small, books, "validate", hb.SYMBOLS)[
                    "variants"
                ].values()
            )
        )

    def test_holdout_gross_gate_is_not_reapplied_even_without_a0(self):
        books = self.books()
        books["A0"] = [replace(t, gross_r=-0.1) for t in books["A0"]]
        for variants in (books, {"A1": books["A1"]}):
            report = sc.build_report(variants, books, "holdout", hb.SYMBOLS)
            self.assertEqual(report["gross_edge_gate"], "NOT_APPLICABLE")
            self.assertTrue(
                all(row["verdict"] == "PASS" for row in report["variants"].values())
            )

    def test_confirmed_holdout_simulates_validate_survivors_only(self):
        calls = []

        def simulate_selected(symbol, split, variants=None):
            variants = sc.VARIANTS if variants is None else variants
            calls.append((split, tuple(variants)))
            start = pd.Timestamp(hb.SPLITS[split][0], tz="UTC")
            return {
                variant: [
                    replace(
                        self.trade,
                        symbol=symbol,
                        entry_time=str(start + pd.Timedelta(minutes=i)),
                        signal_time=str(start + pd.Timedelta(minutes=i - 1)),
                        net_r=0.5 if variant == "A1" else -0.5,
                        gross_r=0.6,
                    )
                    for i in range(13)
                ]
                for variant in variants
            }

        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(
                hb,
                "load_split",
                side_effect=lambda symbols, split: dict.fromkeys(symbols, split),
            ) as load,
            mock.patch.object(sc, "backtest_symbol", side_effect=simulate_selected),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(
                sc.main(["--split", "holdout", "--confirm-holdout", "--json"]), 0
            )
        self.assertEqual(
            [call.args[1] for call in load.call_args_list],
            ["explore", "validate", "holdout"],
        )
        self.assertEqual(
            [variants for split, variants in calls if split == "holdout"], [("A1",)] * 8
        )
        self.assertEqual(
            err.getvalue(),
            "".join(
                [
                    f"{split}: {symbol}\n"
                    for split in ("explore", "validate")
                    for symbol in hb.SYMBOLS
                ]
                + [
                    "WARNING: Holdout is single-use; run exactly once, only by explicit decision.\n"
                ]
                + [f"holdout: {symbol}\n" for symbol in hb.SYMBOLS]
            ),
        )
        report = json.loads(out.getvalue())
        self.assertEqual(set(report["variants"]), {"A1"})
        self.assertEqual(report["variants"]["A1"]["verdict"], "PASS")
        self.assertEqual(report["gross_edge_gate"], "NOT_APPLICABLE")
        self.assertIsNone(report["paired_a2_minus_a1"])

    def test_full_loaded_universe_does_not_require_events_in_every_symbol(self):
        def run_symbol(symbol, split, variants=None):
            start = pd.Timestamp(hb.SPLITS[split][0], tz="UTC")
            rows = (
                []
                if symbol == hb.SYMBOLS[-1]
                else [
                    replace(
                        self.trade,
                        symbol=symbol,
                        entry_time=str(start),
                        net_r=0.1,
                        gross_r=0.2,
                    )
                    for _ in range(15)
                ]
            )
            return {variant: rows for variant in sc.VARIANTS}

        for selected, loaded, verdict in (
            (hb.SYMBOLS, hb.SYMBOLS, "ELIGIBLE_FOR_HOLDOUT"),
            (hb.SYMBOLS[:-1], hb.SYMBOLS[:-1], "DIAGNOSTIC"),
            (hb.SYMBOLS, hb.SYMBOLS[:-1], "DIAGNOSTIC"),
        ):
            out, err = io.StringIO(), io.StringIO()
            with (
                mock.patch.object(
                    hb,
                    "load_split",
                    side_effect=lambda symbols, split: dict.fromkeys(loaded, split),
                ),
                mock.patch.object(sc, "backtest_symbol", side_effect=run_symbol),
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                self.assertEqual(
                    sc.main(["--split", "validate", "--symbols", *selected]), 0
                )
            self.assertEqual(
                err.getvalue(),
                "".join(
                    f"{split}: {symbol}\n"
                    for split in ("explore", "validate")
                    for symbol in loaded
                ),
            )
            report = json.loads(out.getvalue())
            for row in report["variants"].values():
                self.assertEqual(row["verdict"], verdict)
                self.assertEqual(row["trades"], 105)
                self.assertEqual(row["same_sign_symbols"], 7)
                self.assertIsNone(row["per_symbol_net_r"][hb.SYMBOLS[-1]])

    def test_holdout_refused_without_flag_before_read(self):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(hb, "load_split") as load,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            with self.assertRaises(SystemExit) as raised:
                sc.main(["--split", "holdout"])
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertTrue(
            err.getvalue().endswith(
                "error: holdout requires --confirm-holdout; it is single-use\n"
            )
        )
        load.assert_not_called()

    def test_subset_holdout_refused_and_failed_validate_never_reads_holdout(self):
        for args, expected in (
            (["--symbols", "BTCUSDT"], []),
            ([], ["explore", "validate"]),
        ):
            with (
                mock.patch.object(hb, "load_split", return_value={}) as load,
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(
                    sc.main(["--split", "holdout", "--confirm-holdout", *args]), 2
                )
            self.assertEqual([c.args[1] for c in load.call_args_list], expected)

    def test_cli_explore_and_validate_json_only_read_registered_splits(self):
        for split, expected in (
            ("explore", ["explore"]),
            ("validate", ["explore", "validate"]),
        ):
            out, err = io.StringIO(), io.StringIO()
            with (
                mock.patch.object(hb, "load_split", return_value={}) as load,
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                self.assertEqual(sc.main(["--split", split, "--json"]), 0)
            self.assertEqual(err.getvalue(), "")
            self.assertEqual([c.args[1] for c in load.call_args_list], expected)
            report = json.loads(out.getvalue())
            self.assertEqual(report["split"], split)
            self.assertEqual(set(report["variants"]), set(sc.VARIANTS))


if __name__ == "__main__":
    unittest.main()
