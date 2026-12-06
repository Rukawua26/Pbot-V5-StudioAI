import unittest
from datetime import timedelta
from unittest.mock import patch

from core.risk.exit_engine_v1 import ExitEngineV1
from core.time_utils import utc_now

NOW = utc_now()


def _trade(open_time, **overrides):
    trade = {
        "entry": 100.0,
        "pnl": 0.1,
        "side": "BUY",
        "open_time": open_time,
    }
    trade.update(overrides)
    return trade


def _bars(now, open_time, offset_minutes=0.0, timeframe_minutes=60):
    """Independent reference implementation of the legacy wall-clock rule."""
    elapsed = max(0.0, (now - open_time).total_seconds() / 60.0) - max(
        0.0, float(offset_minutes)
    )
    return int(max(0.0, elapsed) // max(1, timeframe_minutes))


class BarsElapsedObservedTimeTest(unittest.TestCase):
    """S3: offset 0 keeps the previous wall-clock result bit-identical."""

    def test_offset_zero_matches_legacy_wall_clock_result(self):
        engine = ExitEngineV1()
        open_time = NOW - timedelta(minutes=250)
        with patch("core.risk.exit_engine_v1.utc_now", return_value=NOW):
            legacy = _bars(NOW, open_time)
            self.assertEqual(legacy, 4)
            self.assertEqual(engine._bars_elapsed(open_time, 60), legacy)
            self.assertEqual(engine._bars_elapsed(open_time, 60, 0.0), legacy)
            self.assertEqual(engine._bars_elapsed(open_time, 60, 0), legacy)

    def test_negative_offset_is_clamped_to_zero(self):
        engine = ExitEngineV1()
        open_time = NOW - timedelta(minutes=250)
        with patch("core.risk.exit_engine_v1.utc_now", return_value=NOW):
            self.assertEqual(engine._bars_elapsed(open_time, 60, -600.0), 4)

    def test_invalid_open_time_returns_zero_even_with_offset(self):
        engine = ExitEngineV1()
        self.assertEqual(engine._bars_elapsed("bad-time", 60, 90.0), 0)

    def test_offset_subtracts_unobserved_minutes(self):
        engine = ExitEngineV1()
        open_time = NOW - timedelta(hours=12)
        with patch("core.risk.exit_engine_v1.utc_now", return_value=NOW):
            self.assertEqual(engine._bars_elapsed(open_time, 60), 12)
            self.assertEqual(engine._bars_elapsed(open_time, 60, 660.0), 1)

    def test_offset_larger_than_elapsed_yields_zero_bars(self):
        engine = ExitEngineV1()
        open_time = NOW - timedelta(hours=12)
        with patch("core.risk.exit_engine_v1.utc_now", return_value=NOW):
            self.assertEqual(engine._bars_elapsed(open_time, 60, 5000.0), 0)


class TimeDecayObservedTimeTest(unittest.TestCase):
    """S1: time decay and flat volatility count observed minutes only."""

    def test_time_decay_fires_on_wall_clock_without_offset(self):
        # PRESERVE: no recovery gap recorded -> previous behaviour.
        engine = ExitEngineV1(time_decay_bars=4, escape_velocity_pct=0.2)
        open_time = NOW - timedelta(minutes=300)
        with patch("core.risk.exit_engine_v1.utc_now", return_value=NOW):
            result = engine.check_time_decay_exit(_trade(open_time))
        self.assertIsNotNone(result)
        self.assertEqual(result["reason"], "TIME_DECAY_ESCAPE_VELOCITY")
        self.assertEqual(result["meta"]["bars_elapsed"], 5)

    def test_time_decay_does_not_fire_when_gap_consumes_wall_clock(self):
        engine = ExitEngineV1(time_decay_bars=4, escape_velocity_pct=0.2)
        open_time = NOW - timedelta(hours=12)
        trade = _trade(open_time, clock_offset_minutes=690.0)
        with patch("core.risk.exit_engine_v1.utc_now", return_value=NOW):
            self.assertIsNone(engine.check_time_decay_exit(trade))

    def test_time_decay_fires_when_observed_minutes_reach_threshold(self):
        engine = ExitEngineV1(time_decay_bars=4, escape_velocity_pct=0.2)
        open_time = NOW - timedelta(hours=12)
        trade = _trade(open_time, clock_offset_minutes=480.0)
        with patch("core.risk.exit_engine_v1.utc_now", return_value=NOW):
            result = engine.check_time_decay_exit(trade)
        self.assertIsNotNone(result)
        self.assertEqual(result["reason"], "TIME_DECAY_ESCAPE_VELOCITY")
        self.assertEqual(result["meta"]["bars_elapsed"], 4)

    def test_flat_volatility_fires_on_wall_clock_without_offset(self):
        # PRESERVE: no recovery gap recorded -> previous behaviour.
        engine = ExitEngineV1(flat_time_decay_bars=3, flat_time_decay_atr_mult=0.5)
        open_time = NOW - timedelta(minutes=300)
        with patch("core.risk.exit_engine_v1.utc_now", return_value=NOW):
            result = engine.check_flat_volatility_exit(
                _trade(open_time), current_price=100.1, current_atr=1.0
            )
        self.assertIsNotNone(result)
        self.assertEqual(result["reason"], "TIME_DECAY_FLAT_VOLATILITY")
        self.assertEqual(result["meta"]["bars_elapsed"], 5)

    def test_flat_volatility_does_not_fire_when_gap_consumes_wall_clock(self):
        engine = ExitEngineV1(flat_time_decay_bars=3, flat_time_decay_atr_mult=0.5)
        open_time = NOW - timedelta(hours=12)
        trade = _trade(open_time, clock_offset_minutes=690.0)
        with patch("core.risk.exit_engine_v1.utc_now", return_value=NOW):
            self.assertIsNone(
                engine.check_flat_volatility_exit(
                    trade, current_price=100.1, current_atr=1.0
                )
            )

    def test_flat_volatility_fires_when_observed_minutes_reach_threshold(self):
        engine = ExitEngineV1(flat_time_decay_bars=3, flat_time_decay_atr_mult=0.5)
        open_time = NOW - timedelta(hours=12)
        trade = _trade(open_time, clock_offset_minutes=540.0)
        with patch("core.risk.exit_engine_v1.utc_now", return_value=NOW):
            result = engine.check_flat_volatility_exit(
                trade, current_price=100.1, current_atr=1.0
            )
        self.assertIsNotNone(result)
        self.assertEqual(result["reason"], "TIME_DECAY_FLAT_VOLATILITY")
        self.assertEqual(result["meta"]["bars_elapsed"], 3)

    def test_evaluate_exit_holds_while_gap_keeps_observed_time_short(self):
        engine = ExitEngineV1()
        open_time = NOW - timedelta(hours=12)
        trade = _trade(open_time, clock_offset_minutes=700.0)
        with patch("core.risk.exit_engine_v1.utc_now", return_value=NOW):
            result = engine.evaluate_exit(trade, current_price=100.05, current_atr=1.0)
        self.assertEqual(result["reason"], "HOLD")


if __name__ == "__main__":
    unittest.main()
