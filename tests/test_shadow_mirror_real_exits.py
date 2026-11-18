"""S8: one exit policy for guardian, close accounting and exit-engine floors."""

import os
import subprocess
import sys
import unittest
from contextlib import ExitStack
from datetime import timedelta
from threading import RLock
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from config import Config
from core import shadow_validation
from core.bot_guardian import run_guardian_loop
from core.risk.exit_engine_v1 import ExitEngineV1
from core.time_utils import utc_now
from core.trade_exit import close_trade


class ShadowMirrorRealExitsTests(unittest.TestCase):
    def setUp(self):
        self.stack = self.enterContext(ExitStack())
        for name, value in {
            "SHADOW_MIRROR_REAL_EXITS": False,
            "SHADOW_HARD_SL_PERCENT": -5.0,
            "REAL_HARD_SL_PERCENT": -3.0,
            "PAPER_MODE": False,
            "VIRTUAL_FEE": 0.001,
            "EXIT_ENGINE_V1_ENABLED": True,
            "TP1_ENABLED": False,
            "TP2_ENABLED": False,
            "MAX_TRADE_DURATION_MINUTES": 240,
            "ATR_TP1_MULTIPLIER": 2.0,
            "TRAILING_ACTIVATION_PNL": 2.0,
            "SHADOW_VALIDATION_ENABLED": True,
            "REGIME_TUNING_ENABLED": False,
            "GENETIC_BATCH_ENABLED": True,
        }.items():
            self.stack.enter_context(patch.object(Config, name, value, create=True))

    def _trade(self, is_shadow=True, simulated_real=False, side="BUY"):
        return {
            "symbol": "TEST/USDT",
            "trade_key": "TEST/USDT",
            "side": side,
            "entry": 100.0,
            "amount": 1.0,
            "leverage": 10,
            "margin_used": 10.0,
            "is_shadow": is_shadow,
            "simulated_real": simulated_real,
            "open_time": utc_now(),
            "status": "OPEN",
            "sl": 80.0 if side == "BUY" else 120.0,
            "tp": 0.0,
            "market_snapshot": {},
        }

    def _guardian(self, trade, price):
        bot = SimpleNamespace(
            lock=RLock(),
            price_lock=RLock(),
            is_running=True,
            active_trades={"TEST/USDT": trade},
            live_prices={"TESTUSDT": price},
            brain=SimpleNamespace(pending_model_update=False),
            monitor_open_trades=MagicMock(),
            sync_wallet=MagicMock(),
            close_trade=MagicMock(),
            log=MagicMock(),
            exit_engine=SimpleNamespace(
                evaluate_exit=MagicMock(return_value={"should_exit": False})
            ),
            _exit_eval_last_log={},
            _guardian_stats={"loops": 0, "work_s": 0.0, "sleep_s": 0.0},
        )
        bot.monitor_open_trades.side_effect = lambda: setattr(bot, "is_running", False)
        with (
            patch("core.bot_guardian.time.sleep"),
            patch("core.bot_guardian.append_runtime_metric") as metric,
        ):
            run_guardian_loop(bot)
        metric.assert_not_called()  # No swallowed guardian errors.
        self.assertEqual(bot._guardian_stats["loops"], 1)
        return bot

    def _assert_guardian(
        self,
        mirror,
        shadow,
        simulated,
        adverse,
        expected_pnl,
        hard_sl,
    ):
        for side in ("BUY", "SELL"):
            with self.subTest(side=side):
                trade = self._trade(shadow, simulated, side)
                price = 100.0 + (-adverse if side == "BUY" else adverse)
                with patch.object(Config, "SHADOW_MIRROR_REAL_EXITS", mirror):
                    bot = self._guardian(trade, price)
                # Fees are computed on both legs, independently of PnL basis.
                fee = (100.0 + price) * 0.001
                basis = 10.0 if (shadow or simulated) and not mirror else 100.0
                self.assertAlmostEqual(trade["pnl"], expected_pnl - fee / basis * 100)
                if hard_sl is None:
                    bot.close_trade.assert_not_called()
                    bot.exit_engine.evaluate_exit.assert_called()
                else:
                    bot.close_trade.assert_called_once_with(
                        "TEST/USDT", f"Hard SL ({hard_sl}%)", price
                    )
                    bot.exit_engine.evaluate_exit.assert_not_called()

    def test_shadow_flag_off_keeps_margin_basis_and_shadow_hard_sl(self):
        self._assert_guardian(False, True, False, 1.0, -10.0, -5.0)

    def test_shadow_flag_off_does_not_use_real_threshold(self):
        self._assert_guardian(False, True, False, 0.2, -2.0, None)

    def test_shadow_flag_on_uses_notional_and_holds_at_one_percent(self):
        self._assert_guardian(True, True, False, 1.0, -1.0, None)

    def test_shadow_flag_on_closes_at_three_percent_before_exit_engine(self):
        self._assert_guardian(True, True, False, 3.0, -3.0, -3.0)

    def test_real_is_identical_with_flag_off_and_on(self):
        for mirror in (False, True):
            with self.subTest(mirror=mirror):
                self._assert_guardian(mirror, False, False, 1.0, -1.0, None)
                self._assert_guardian(mirror, False, False, 3.0, -3.0, -3.0)

    def test_simulated_paper_flag_off_keeps_margin_and_real_threshold(self):
        with patch.object(Config, "PAPER_MODE", True):
            self._assert_guardian(False, False, True, 0.2, -2.0, -3.0)

    def test_simulated_paper_flag_on_uses_real_basis_and_threshold(self):
        with patch.object(Config, "PAPER_MODE", True):
            self._assert_guardian(True, False, True, 1.0, -1.0, None)
            self._assert_guardian(True, False, True, 3.0, -3.0, -3.0)

    def test_exit_engine_floors_match_guardian_in_each_mode(self):
        engine = ExitEngineV1()
        for mirror in (False, True):
            for shadow, simulated in ((True, False), (False, True), (False, False)):
                threshold = -5.0 if shadow and not mirror else -3.0
                for pnl in (threshold - 0.01, threshold, threshold + 0.01, -4.0):
                    with self.subTest(
                        mirror=mirror, shadow=shadow, simulated=simulated, pnl=pnl
                    ):
                        trade = self._trade(shadow, simulated)
                        trade.update(pnl=pnl, open_time=utc_now() - timedelta(hours=10))
                        with patch.object(Config, "SHADOW_MIRROR_REAL_EXITS", mirror):
                            results = (
                                engine.check_time_decay_exit(trade),
                                engine.check_flat_volatility_exit(trade, 100.1, 1.0),
                            )
                        for result, reason in zip(
                            results,
                            (
                                "TIME_DECAY_ESCAPE_VELOCITY",
                                "TIME_DECAY_FLAT_VOLATILITY",
                            ),
                        ):
                            with self.subTest(check=reason):
                                if pnl <= threshold:
                                    self.assertIsNone(result)
                                else:
                                    self.assertTrue(result["should_exit"])
                                    self.assertEqual(result["reason"], reason)

    def test_close_metrics_follow_guardian_basis_without_changing_dollars(self):
        for mirror in (False, True):
            for shadow, simulated in ((True, False), (False, True), (False, False)):
                with self.subTest(mirror=mirror, shadow=shadow, simulated=simulated):
                    trade = self._trade(shadow, simulated)
                    bot = SimpleNamespace(
                        lock=RLock(),
                        db_lock=RLock(),
                        balance=100.0,
                        available_balance=90.0,
                        active_trades={"TEST/USDT": trade},
                        recent_closed_trades=[],
                        log=MagicMock(),
                        brain=MagicMock(),
                        execution=MagicMock(),
                        risk_engine=MagicMock(),
                        _get_market_regime=MagicMock(return_value="RANGE"),
                        _check_recent_mfe_health=MagicMock(),
                        _update_dynamic_risk=MagicMock(),
                        cooldown_pairs={},
                    )
                    bot.brain.check_eureka_status.return_value = ("UNKNOWN", {})
                    bot.brain.get_recent_exit_confidence_stagnation.return_value = None
                    bot.execution.close_position.return_value = {
                        "id": "exit-1",
                        "status": "closed",
                    }
                    bot.execution.fetch_my_trades.return_value = [
                        {"fee": {"currency": "USDT", "cost": 0.199}}
                    ]
                    with ExitStack() as stack:
                        stack.enter_context(
                            patch.object(Config, "SHADOW_MIRROR_REAL_EXITS", mirror)
                        )
                        stack.enter_context(
                            patch.object(Config, "PAPER_MODE", simulated)
                        )
                        for target in (
                            "time.sleep",
                            "send_telegram_msg",
                            "set_symbol_cooldown",
                            "append_execution_event",
                            "append_runtime_metric",
                            "emit_shadow_trade_closed",
                        ):
                            stack.enter_context(patch("core.trade_exit." + target))
                        stack.enter_context(
                            patch(
                                "core.trade_exit._exchange_position_is_flat",
                                return_value=True,
                            )
                        )
                        close_trade(bot, "TEST/USDT", "MANUAL", 99.0)
                    bot.brain.log_trade.assert_called_once()
                    logged = bot.brain.log_trade.call_args.args[0]
                    expected_pct = (
                        -11.99 if (shadow or simulated) and not mirror else -1.199
                    )
                    self.assertAlmostEqual(logged["pnl_percent"], expected_pct)
                    self.assertAlmostEqual(logged["pnl_usd"], -1.199)
                    self.assertAlmostEqual(logged["fees"], 0.199)
                    self.assertEqual(bot.active_trades, {})
                    self.assertAlmostEqual(
                        bot.recent_closed_trades[0]["pnl"], expected_pct
                    )
                    bot.risk_engine.record_trade_result.assert_called_once_with(
                        "TEST/USDT", logged["pnl_percent"]
                    )
                    if shadow or simulated:
                        bot.execution.close_position.assert_not_called()
                        self.assertAlmostEqual(bot.balance, 98.801)
                        self.assertAlmostEqual(bot.available_balance, 98.801)
                    else:
                        bot.execution.close_position.assert_called_once()

    def test_snapshot_and_fingerprint_include_flag(self):
        payloads = []
        with patch("core.shadow_validation.append_runtime_metric") as append:
            for mirror in (False, True, False):
                with patch.object(Config, "SHADOW_MIRROR_REAL_EXITS", mirror):
                    shadow_validation.emit_config_snapshot()
                    payload = append.call_args.args[1]
                    self.assertEqual(payload["shadow_mirror_real_exits"], mirror)
                    self.assertEqual(
                        payload["config_values"]["shadow_mirror_real_exits"], mirror
                    )
                    payloads.append(payload)
        self.assertNotEqual(
            payloads[0]["config_fingerprint"], payloads[1]["config_fingerprint"]
        )
        self.assertEqual(
            payloads[0]["config_fingerprint"], payloads[2]["config_fingerprint"]
        )
        self.assertEqual(payloads[0]["run_id"], payloads[1]["run_id"])

    def test_flag_defaults_off_and_accepts_env_override_without_dotenv(self):
        code = (
            "import dotenv; dotenv.load_dotenv = lambda *a, **k: False; "
            "from config import Config; print(Config.SHADOW_MIRROR_REAL_EXITS)"
        )
        for value, expected in (
            (None, "False\n"),
            ("true", "True\n"),
            ("false", "False\n"),
        ):
            with self.subTest(value=value):
                env = dict(os.environ)
                env.pop("SNIPER_PORTABLE_BASE_DIR", None)
                env.pop("SHADOW_MIRROR_REAL_EXITS", None)
                if value is not None:
                    env["SHADOW_MIRROR_REAL_EXITS"] = value
                result = subprocess.run(
                    [sys.executable, "-c", code],
                    env=env,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, expected)
                self.assertEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()
