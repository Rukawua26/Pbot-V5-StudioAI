"""S1/S3: el Time Limit del guardian mide tiempo observado, no reloj de pared.

T6: una posicion restaurada tras un apagado no se cierra en el primer tick por
`MAX_TRADE_DURATION_MINUTES`; con offset 0 el resultado (y el texto del motivo)
es exactamente el de siempre.
"""

import unittest
from contextlib import ExitStack
from datetime import timedelta
from threading import RLock
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from config import Config
from core.bot_guardian import run_guardian_loop
from core.time_utils import utc_now

NOW = utc_now()


class GuardianTimeLimitObservedTest(unittest.TestCase):
    def setUp(self):
        self.stack = self.enterContext(ExitStack())
        for name, value in {
            "PAPER_MODE": False,
            "VIRTUAL_FEE": 0.001,
            "EXIT_ENGINE_V1_ENABLED": True,
            "TP1_ENABLED": False,
            "TP2_ENABLED": False,
            "TRAIL_AFTER_TP1": False,
            "MAX_TRADE_DURATION_MINUTES": 60,
            "ATR_TP1_MULTIPLIER": 2.0,
            "TRAILING_ACTIVATION_PNL": 2.0,
            "EXIT_RECOVERY_GAP_MINUTES": 30.0,
        }.items():
            self.stack.enter_context(patch.object(Config, name, value, create=True))

    def _trade(self, opened_minutes_ago, **overrides):
        trade = {
            "symbol": "TEST/USDT",
            "trade_key": "TEST/USDT",
            "side": "BUY",
            "entry": 100.0,
            "amount": 1.0,
            "leverage": 10,
            "margin_used": 100.0,
            "is_shadow": True,
            "open_time": (NOW - timedelta(minutes=opened_minutes_ago)).isoformat(),
            "last_guardian_check": utc_now().isoformat(),
            "status": "OPEN",
            "sl": 80.0,
            "tp": 0.0,
            "market_snapshot": {},
            "entry_confidence": 75.0,
            "current_confidence": 75.0,
        }
        trade.update(overrides)
        return trade

    def _run_guardian(self, trade, price):
        bot = SimpleNamespace(
            lock=RLock(),
            db_lock=RLock(),
            price_lock=RLock(),
            is_running=True,
            active_trades={"TEST/USDT": trade},
            live_prices={"TESTUSDT": price},
            brain=SimpleNamespace(
                pending_model_update=False,
                save_active_trade_state=MagicMock(return_value=True),
            ),
            monitor_open_trades=MagicMock(),
            sync_wallet=MagicMock(),
            close_trade=MagicMock(),
            log=MagicMock(),
            ghost_model=None,
            risk_engine=SimpleNamespace(
                should_abort_trade=MagicMock(return_value=(False, "CONF_OK")),
                should_defer_confidence_exit_for_fee_noise=MagicMock(
                    return_value=(False, "NO_DEFER")
                ),
            ),
            exit_engine=SimpleNamespace(
                evaluate_exit=MagicMock(
                    return_value={"should_exit": False, "reason": "HOLD"}
                )
            ),
            _exit_eval_last_log={},
            _guardian_stats={
                "loops": 0,
                "work_s": 0.0,
                "sleep_s": 0.0,
                "bailout_count": 0,
            },
        )
        bot.monitor_open_trades.side_effect = lambda: setattr(bot, "is_running", False)
        with (
            patch("core.bot_guardian.time.sleep"),
            patch("core.bot_guardian.append_runtime_metric") as metric,
        ):
            run_guardian_loop(bot)
        metric.assert_not_called()  # ningun error tragado en el tick
        self.assertEqual(bot._guardian_stats["loops"], 1)
        return bot

    def _assert_no_close(self, bot):
        bot.close_trade.assert_not_called()

    # --- S3: sin offset (o con offset 0) el comportamiento es el de siempre ---

    def test_preserves_wall_clock_close_without_offset(self):
        trade = self._trade(120)  # sin clock_offset_minutes
        bot = self._run_guardian(trade, price=99.9)
        bot.close_trade.assert_called_once_with("TEST/USDT", "Time Limit 60m", 99.9)

    def test_preserves_wall_clock_close_with_explicit_zero_offset(self):
        trade = self._trade(120, clock_offset_minutes=0.0)
        bot = self._run_guardian(trade, price=99.9)
        bot.close_trade.assert_called_once_with("TEST/USDT", "Time Limit 60m", 99.9)

    def test_preserves_warning_when_winning_below_double_limit(self):
        trade = self._trade(90)
        bot = self._run_guardian(trade, price=100.3)  # PnL > 0
        self._assert_no_close(bot)
        self.assertTrue(trade["time_limit_warning"])
        logged = " ".join(str(call.args[0]) for call in bot.log.call_args_list)
        self.assertIn("Superado Time Limit 60m pero PnL", logged)

    def test_preserves_forced_close_above_double_limit(self):
        trade = self._trade(130)
        bot = self._run_guardian(trade, price=100.3)  # PnL > 0
        bot.close_trade.assert_called_once_with(
            "TEST/USDT", "Time Limit 60m (Force)", 100.3
        )

    def test_corrupt_or_negative_offset_falls_back_to_wall_clock(self):
        for offset in ("junk", -5000.0, float("nan"), None):
            with self.subTest(offset=offset):
                trade = self._trade(120, clock_offset_minutes=offset)
                bot = self._run_guardian(trade, price=99.9)
                bot.close_trade.assert_called_once_with(
                    "TEST/USDT", "Time Limit 60m", 99.9
                )

    # --- S1: una posicion restaurada no se cierra por el hueco de apagado ---

    def test_restored_after_shutdown_is_not_closed_on_first_tick(self):
        trade = self._trade(
            720, last_guardian_check=(NOW - timedelta(hours=12)).isoformat()
        )
        bot = self._run_guardian(trade, price=99.9)
        self._assert_no_close(bot)
        self.assertNotIn("time_limit_warning", trade)
        # El hueco queda registrado (S2/T2) mediante el mismo offset.
        self.assertAlmostEqual(trade["clock_offset_minutes"], 720.0, delta=1.0)
        bot.brain.save_active_trade_state.assert_called_once_with("TEST/USDT", trade)

    def test_offset_keeps_limit_armed_while_observed_time_is_short(self):
        trade = self._trade(700, clock_offset_minutes=660.0)
        bot = self._run_guardian(trade, price=99.9)
        self._assert_no_close(bot)
        self.assertNotIn("time_limit_warning", trade)

    def test_limit_still_fires_when_observed_time_reaches_threshold(self):
        trade = self._trade(700, clock_offset_minutes=630.0)
        bot = self._run_guardian(trade, price=99.9)
        bot.close_trade.assert_called_once_with("TEST/USDT", "Time Limit 60m", 99.9)


if __name__ == "__main__":
    unittest.main()
