"""Tests for the session-by-session shadow report comparison."""

import json
import tempfile
import unittest
from pathlib import Path

from tools.shadow_session_compare import (
    add_deltas,
    find_trade_metrics,
    load,
    main,
    render,
    summarize,
)


def _report(start: str, **metrics) -> dict:
    trades = {
        "closed": 4,
        "winrate_pct": 25.0,
        "expectancy_pct": -0.12,
        "expectancy_usd": -0.48,
        "profit_factor": 0.62,
        "total_pnl_usd": -1.92,
        "fees_usd": 0.4,
        "by_regime": {"RANGE": 3, "BEAR_TREND": 1},
    }
    trades.update(metrics)
    return {"selection": {"start": start, "campaign": "c"}, "trades": trades}


class FindTradeMetricsTest(unittest.TestCase):
    def test_reads_the_named_block(self):
        report = _report("2026-12-09T10:00:00")
        self.assertEqual(find_trade_metrics(report)["closed"], 4)

    def test_finds_the_block_under_another_key(self):
        # A renamed key must not silently compare nothing.
        report = {"summary": {"winrate_pct": 50.0, "expectancy_pct": 0.1}}
        self.assertEqual(find_trade_metrics(report)["winrate_pct"], 50.0)

    def test_missing_block_is_empty_not_an_error(self):
        self.assertEqual(find_trade_metrics({"selection": {}}), {})


class DeltaTest(unittest.TestCase):
    def test_delta_is_against_the_first_session(self):
        rows = add_deltas(
            [
                {"expectancy_usd": -0.50, "profit_factor": 0.6},
                {"expectancy_usd": -0.20, "profit_factor": 0.9},
            ]
        )
        self.assertEqual(rows[1]["delta_expectancy_usd"], 0.3)
        self.assertEqual(rows[1]["delta_profit_factor"], 0.3)
        self.assertNotIn("delta_expectancy_usd", rows[0])

    def test_delta_is_none_when_either_side_is_missing(self):
        rows = add_deltas([{"expectancy_usd": None}, {"expectancy_usd": -0.2}])
        self.assertIsNone(rows[1]["delta_expectancy_usd"])


class RenderTest(unittest.TestCase):
    def test_table_shows_the_numbers_and_the_regimes(self):
        rows = add_deltas(
            [
                summarize(_report("2026-12-09T10:00:00"), Path("s1.json")),
                summarize(_report("2026-12-10T10:00:00", closed=6), Path("s2.json")),
            ]
        )
        table = render(rows)
        self.assertIn("2026-12-09", table)
        self.assertIn("2026-12-10", table)
        self.assertIn("RANGE:3", table)
        self.assertIn("-0.48", table)

    def test_missing_values_render_as_a_dash(self):
        row = summarize({"selection": {}}, Path("empty.json"))
        self.assertIn("—", render([row]))


class LoadTest(unittest.TestCase):
    def test_reads_files_in_argument_order(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = []
            for index, start in enumerate(
                ("2026-12-09T10:00:00", "2026-12-10T10:00:00")
            ):
                path = Path(directory) / f"s{index}.json"
                path.write_text(json.dumps(_report(start)))
                paths.append(path)
            rows = load(paths)
        self.assertEqual([row["session"] for row in rows], ["2026-12-09", "2026-12-10"])
        self.assertEqual(rows[0]["source"], "s0.json")

    def test_invalid_json_fails_closed_with_the_path(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broken.json"
            path.write_text("{not json")
            with self.assertRaises(SystemExit) as caught:
                load([path])
        self.assertIn("broken.json", str(caught.exception))

    def test_cli_json_mode_round_trips(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "s0.json"
            path.write_text(json.dumps(_report("2026-12-09T10:00:00")))
            self.assertEqual(main([str(path)]), 0)
            self.assertEqual(main([str(path), "--json"]), 0)


if __name__ == "__main__":
    unittest.main()
