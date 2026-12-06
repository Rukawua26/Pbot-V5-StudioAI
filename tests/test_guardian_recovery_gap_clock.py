import unittest
from datetime import timedelta
from threading import RLock
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from config import Config
from core.bot_guardian import _observe_trade_clock
from core.time_utils import utc_now

NOW = utc_now()


def _bot():
    return SimpleNamespace(
        db_lock=RLock(),
        log=MagicMock(),
        brain=SimpleNamespace(save_active_trade_state=MagicMock(return_value=True)),
    )


def _trade(**overrides):
    trade = {
        "symbol": "BTCUSDT",
        "trade_key": "BTCUSDT",
        "open_time": (NOW - timedelta(hours=12)).isoformat(),
        "is_shadow": False,
    }
    trade.update(overrides)
    return trade


class GuardianRecoveryGapClockTest(unittest.TestCase):
    """S1/S6/S7: the guardian accumulates unobserved minutes on one scalar."""

    def test_normal_tick_does_not_accumulate_offset(self):
        trade = _trade(last_guardian_check=(NOW - timedelta(minutes=2)).isoformat())
        bot = _bot()
        gap = _observe_trade_clock(bot, "BTCUSDT", trade, NOW)
        self.assertFalse(gap)
        self.assertEqual(float(trade.get("clock_offset_minutes", 0.0)), 0.0)
        self.assertNotIn("recovery_gap_minutes", trade)
        self.assertEqual(trade["last_guardian_check"], NOW.isoformat())
        bot.brain.save_active_trade_state.assert_not_called()

    def test_gap_accumulates_offset_and_persists_state(self):
        trade = _trade(last_guardian_check=(NOW - timedelta(minutes=600)).isoformat())
        bot = _bot()
        gap = _observe_trade_clock(bot, "BTCUSDT", trade, NOW)
        self.assertTrue(gap)
        self.assertAlmostEqual(trade["clock_offset_minutes"], 600.0, places=6)
        self.assertAlmostEqual(trade["recovery_gap_minutes"], 600.0, places=6)
        self.assertEqual(trade["recovery_gap_at"], NOW.isoformat())
        self.assertEqual(trade["recovery_gap_count"], 1)
        self.assertEqual(trade["last_guardian_check"], NOW.isoformat())
        bot.brain.save_active_trade_state.assert_called_once_with("BTCUSDT", trade)

    def test_gap_does_not_rewrite_open_time(self):
        open_time = (NOW - timedelta(hours=12)).isoformat()
        trade = _trade(
            open_time=open_time,
            last_guardian_check=(NOW - timedelta(minutes=600)).isoformat(),
        )
        _observe_trade_clock(_bot(), "BTCUSDT", trade, NOW)
        self.assertEqual(trade["open_time"], open_time)

    def test_second_gap_stacks_on_previous_offset(self):
        trade = _trade(
            clock_offset_minutes=120.0,
            last_guardian_check=(NOW - timedelta(minutes=60)).isoformat(),
        )
        _observe_trade_clock(_bot(), "BTCUSDT", trade, NOW)
        self.assertAlmostEqual(trade["clock_offset_minutes"], 180.0, places=6)
        self.assertAlmostEqual(trade["recovery_gap_minutes"], 60.0, places=6)
        self.assertEqual(trade["recovery_gap_count"], 1)

    def test_gap_threshold_comes_from_config(self):
        trade = _trade(last_guardian_check=(NOW - timedelta(minutes=10)).isoformat())
        with patch.object(Config, "EXIT_RECOVERY_GAP_MINUTES", 5):
            self.assertTrue(_observe_trade_clock(_bot(), "BTCUSDT", trade, NOW))
        self.assertAlmostEqual(trade["clock_offset_minutes"], 10.0, places=6)

    def test_delta_below_threshold_is_not_a_gap(self):
        trade = _trade(last_guardian_check=(NOW - timedelta(minutes=10)).isoformat())
        with patch.object(Config, "EXIT_RECOVERY_GAP_MINUTES", 15):
            self.assertFalse(_observe_trade_clock(_bot(), "BTCUSDT", trade, NOW))
        self.assertEqual(float(trade.get("clock_offset_minutes", 0.0)), 0.0)

    def test_default_threshold_is_thirty_minutes(self):
        below = _trade(last_guardian_check=(NOW - timedelta(minutes=29)).isoformat())
        above = _trade(last_guardian_check=(NOW - timedelta(minutes=31)).isoformat())
        self.assertFalse(_observe_trade_clock(_bot(), "BTCUSDT", below, NOW))
        self.assertTrue(_observe_trade_clock(_bot(), "BTCUSDT", above, NOW))

    def test_missing_last_check_uses_open_time_baseline(self):
        trade = _trade(open_time=(NOW - timedelta(hours=12)).isoformat())
        gap = _observe_trade_clock(_bot(), "BTCUSDT", trade, NOW)
        self.assertTrue(gap)
        self.assertAlmostEqual(trade["clock_offset_minutes"], 720.0, places=6)

    def test_missing_timestamps_only_stamps_observation(self):
        trade = {"symbol": "BTCUSDT", "trade_key": "BTCUSDT"}
        bot = _bot()
        gap = _observe_trade_clock(bot, "BTCUSDT", trade, NOW)
        self.assertFalse(gap)
        self.assertEqual(trade["last_guardian_check"], NOW.isoformat())
        self.assertNotIn("clock_offset_minutes", trade)
        bot.brain.save_active_trade_state.assert_not_called()

    def test_future_timestamp_does_not_inflate_offset(self):
        trade = _trade(last_guardian_check=(NOW + timedelta(minutes=10)).isoformat())
        self.assertFalse(_observe_trade_clock(_bot(), "BTCUSDT", trade, NOW))
        self.assertEqual(float(trade.get("clock_offset_minutes", 0.0)), 0.0)

    def test_corrupt_offset_is_treated_as_zero(self):
        trade = _trade(
            clock_offset_minutes="not-a-number",
            last_guardian_check=(NOW - timedelta(minutes=60)).isoformat(),
        )
        _observe_trade_clock(_bot(), "BTCUSDT", trade, NOW)
        self.assertAlmostEqual(trade["clock_offset_minutes"], 60.0, places=6)

    def test_gap_detection_is_mode_agnostic(self):
        # S8: PAPER/SHADOW/REAL share the same observation rule.
        real = _trade(
            is_shadow=False,
            last_guardian_check=(NOW - timedelta(minutes=90)).isoformat(),
        )
        shadow = _trade(
            is_shadow=True,
            last_guardian_check=(NOW - timedelta(minutes=90)).isoformat(),
        )
        _observe_trade_clock(_bot(), "BTCUSDT", real, NOW)
        _observe_trade_clock(_bot(), "BTCUSDT", shadow, NOW)
        self.assertAlmostEqual(
            real["clock_offset_minutes"], shadow["clock_offset_minutes"], places=6
        )


class RecoveryGapThresholdSanitizationTest(unittest.TestCase):
    """S6/T7: un umbral no positivo o no numerico nunca envenena el reloj.

    Con `EXIT_RECOVERY_GAP_MINUTES <= 0` todo tick normal seria un hueco: el
    offset creceria sin control y time-decay/flat-vol quedarian desactivados
    para siempre. El umbral invalido cae al default documentado (30 min).
    """

    INVALID_THRESHOLDS = (0, 0.0, -1, -30.0, "not-a-number", None, float("nan"))

    def test_invalid_threshold_never_turns_a_normal_tick_into_a_gap(self):
        for threshold in self.INVALID_THRESHOLDS:
            with self.subTest(threshold=threshold):
                trade = _trade(
                    last_guardian_check=(NOW - timedelta(minutes=2)).isoformat()
                )
                bot = _bot()
                with patch.object(
                    Config, "EXIT_RECOVERY_GAP_MINUTES", threshold, create=True
                ):
                    self.assertFalse(_observe_trade_clock(bot, "BTCUSDT", trade, NOW))
                self.assertNotIn("clock_offset_minutes", trade)
                self.assertNotIn("recovery_gap_minutes", trade)
                self.assertNotIn("recovery_gap_count", trade)
                self.assertEqual(trade["last_guardian_check"], NOW.isoformat())
                bot.brain.save_active_trade_state.assert_not_called()

    def test_invalid_threshold_enforces_the_documented_thirty_minutes(self):
        for threshold in self.INVALID_THRESHOLDS:
            with self.subTest(threshold=threshold):
                below = _trade(
                    last_guardian_check=(NOW - timedelta(minutes=20)).isoformat()
                )
                above = _trade(
                    last_guardian_check=(NOW - timedelta(minutes=45)).isoformat()
                )
                with patch.object(
                    Config, "EXIT_RECOVERY_GAP_MINUTES", threshold, create=True
                ):
                    self.assertFalse(
                        _observe_trade_clock(_bot(), "BTCUSDT", below, NOW)
                    )
                    self.assertTrue(_observe_trade_clock(_bot(), "BTCUSDT", above, NOW))
                self.assertAlmostEqual(above["clock_offset_minutes"], 45.0, places=6)
                self.assertAlmostEqual(above["recovery_gap_minutes"], 45.0, places=6)

    def test_positive_threshold_is_still_honoured(self):
        # PRESERVE: un umbral valido configurado a mano sigue mandando.
        trade = _trade(last_guardian_check=(NOW - timedelta(minutes=2)).isoformat())
        with patch.object(Config, "EXIT_RECOVERY_GAP_MINUTES", 0.5):
            self.assertTrue(_observe_trade_clock(_bot(), "BTCUSDT", trade, NOW))
        self.assertAlmostEqual(trade["clock_offset_minutes"], 2.0, places=6)

    def test_config_keeps_a_positive_default(self):
        # PRESERVE: el default de fabrica no cambia (30 min, S6).
        from core.config.manager import Config as ManagerConfig

        self.assertGreater(float(ManagerConfig.EXIT_RECOVERY_GAP_MINUTES), 0.0)


if __name__ == "__main__":
    unittest.main()
