import copy
import io
import unittest
from contextlib import ExitStack, redirect_stdout
from datetime import timedelta
from threading import RLock
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from config import Config
from core import bot_guardian, trade_helpers
from core.bot_guardian import _observe_trade_clock, run_guardian_loop
from core.time_utils import parse_datetime_utc, utc_now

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
        # T8/R1: el sello de observacion se persiste con throttle, asi que este test
        # fija el marcador de persistencia para seguir midiendo lo suyo: un tick
        # normal no acumula offset ni escribe estado por hueco.
        trade = _trade(
            last_guardian_check=(NOW - timedelta(minutes=2)).isoformat(),
            last_guardian_check_persisted_at=(NOW - timedelta(minutes=1)).isoformat(),
        )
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


class RecoveryGapThresholdFloorTest(unittest.TestCase):
    """T8/R3-threshold-no-floor: un umbral positivo diminuto tampoco vale.

    Con `EXIT_RECOVERY_GAP_MINUTES=0.5` cada tick del guardian (segundos) supera el
    umbral: todo tick seria un hueco, el offset creceria sin control, time-decay y
    flat-vol quedarian desarmados y la DB se escribiria en cada tick. El suelo se
    aplica en el punto de comparacion y se avisa una sola vez.
    """

    def test_tiny_positive_threshold_cannot_disarm_the_clock(self):
        floor = trade_helpers.EXIT_RECOVERY_GAP_MIN_MINUTES
        self.assertGreaterEqual(floor, 1.0)  # minutos: muy por encima de un tick
        buffer = io.StringIO()
        with (
            patch.object(trade_helpers, "_RECOVERY_GAP_WARNED", set(), create=True),
            redirect_stdout(buffer),
        ):
            self.assertEqual(
                trade_helpers.exit_recovery_gap_threshold_minutes(0.5), floor
            )
            # Un valor valido por encima del suelo no se toca (PRESERVE).
            self.assertAlmostEqual(
                trade_helpers.exit_recovery_gap_threshold_minutes(30.0),
                30.0,
                places=9,
            )
            trade = _trade(last_guardian_check=(NOW - timedelta(minutes=2)).isoformat())
            bot = _bot()
            with patch.object(Config, "EXIT_RECOVERY_GAP_MINUTES", 0.5):
                self.assertFalse(_observe_trade_clock(bot, "BTCUSDT", trade, NOW))
            self.assertNotIn("clock_offset_minutes", trade)
            self.assertNotIn("recovery_gap_minutes", trade)
            self.assertNotIn("recovery_gap_count", trade)
            self.assertEqual(trade["last_guardian_check"], NOW.isoformat())
            for _ in range(3):
                self.assertEqual(
                    trade_helpers.exit_recovery_gap_threshold_minutes(0.5), floor
                )
            logged = " ".join(str(c.args[0]) for c in bot.log.call_args_list)
            self.assertNotIn("RECOVERY_GAP", logged)
        self.assertEqual(buffer.getvalue().count("EXIT_RECOVERY_GAP_MINUTES"), 1)


class InvalidThresholdWarningTest(unittest.TestCase):
    """T8/R1-silent-threshold-fallback: la sustitucion tiene que ser visible.

    Un valor no interpretable cae al default documentado (30 min) exactamente una
    vez, con una linea de aviso; nunca en silencio y nunca una vez por tick.
    """

    def test_invalid_threshold_warns_once_and_uses_the_documented_default(self):
        buffer = io.StringIO()
        with (
            patch.object(trade_helpers, "_RECOVERY_GAP_WARNED", set(), create=True),
            redirect_stdout(buffer),
            patch.object(Config, "EXIT_RECOVERY_GAP_MINUTES", "not-a-number"),
        ):
            for _ in range(5):
                self.assertAlmostEqual(
                    trade_helpers.exit_recovery_gap_threshold_minutes("not-a-number"),
                    30.0,
                    places=9,
                )
            trade = _trade(
                last_guardian_check=(NOW - timedelta(minutes=45)).isoformat()
            )
            bot = _bot()
            self.assertTrue(_observe_trade_clock(bot, "BTCUSDT", trade, NOW))
            self.assertAlmostEqual(trade["recovery_gap_minutes"], 45.0, places=6)
        warnings = buffer.getvalue()
        self.assertEqual(warnings.count("EXIT_RECOVERY_GAP_MINUTES"), 1)
        self.assertIn("30", warnings)


class ObservationPersistThrottleTest(unittest.TestCase):
    """T8/R1-gap-overcount-after-hard-crash: el baseline persistido no puede envejecer.

    Si el proceso muere de golpe, todo lo no persistido se contabiliza como no
    observado al reiniciar. El sello se persiste con throttle (nunca por tick) para
    que el sobre-conteo quede acotado a ese intervalo.
    """

    def test_persisted_baseline_is_refreshed_with_a_bounded_interval(self):
        trade = _trade(
            open_time=(NOW - timedelta(hours=6)).isoformat(),
            last_guardian_check=NOW.isoformat(),
        )
        persisted = []
        bot = SimpleNamespace(
            db_lock=RLock(),
            log=MagicMock(),
            brain=SimpleNamespace(
                save_active_trade_state=MagicMock(
                    side_effect=lambda key, state: persisted.append(
                        copy.deepcopy(state)
                    )
                )
            ),
        )
        moment = NOW
        ticks = 60  # 60 ticks de 1 min: una hora observada, ningun hueco
        for _ in range(ticks):
            moment += timedelta(minutes=1)
            self.assertFalse(_observe_trade_clock(bot, "BTCUSDT", trade, moment))
        self.assertNotIn("clock_offset_minutes", trade)
        self.assertTrue(persisted, "el baseline tiene que persistirse periodicamente")
        self.assertIn("last_guardian_check", persisted[-1])
        staleness = (
            moment - parse_datetime_utc(persisted[-1]["last_guardian_check"])
        ).total_seconds() / 60.0
        self.assertLessEqual(
            staleness, bot_guardian.OBSERVATION_PERSIST_MINUTES + 1.0, "baseline viejo"
        )
        self.assertLessEqual(len(persisted), ticks // 3)  # jamas una escritura por tick


class GuardianSkippedTradeObservationTest(unittest.TestCase):
    """T8/R3-phantom-gap-skip-path: un trade omitido no acumula tiempo fantasma.

    Un trade en `PARTIAL_FILL` se omite en el loop del guardian. Si la observacion
    se sella despues de esa guarda, el tramo omitido se contabiliza como hueco de
    monitoreo cuando el trade vuelve a `OPEN`, y desarma las salidas por tiempo.
    """

    def setUp(self):
        stack = self.enterContext(ExitStack())
        for name, value in {
            "PAPER_MODE": False,
            "VIRTUAL_FEE": 0.001,
            "EXIT_ENGINE_V1_ENABLED": True,
            "TP1_ENABLED": False,
            "TP2_ENABLED": False,
            "TRAIL_AFTER_TP1": False,
            "MAX_TRADE_DURATION_MINUTES": 600,
            "ATR_TP1_MULTIPLIER": 2.0,
            "TRAILING_ACTIVATION_PNL": 2.0,
            "EXIT_RECOVERY_GAP_MINUTES": 30.0,
        }.items():
            stack.enter_context(patch.object(Config, name, value, create=True))
        for target in (
            "append_execution_event",
            "append_runtime_metric",
            "_handle_tp1",
        ):
            stack.enter_context(patch(f"core.bot_guardian.{target}"))
        stack.enter_context(patch("core.bot_guardian.time.sleep"))

    def _trade(self, status, observed_at):
        return {
            "symbol": "TEST/USDT",
            "trade_key": "TEST/USDT",
            "side": "BUY",
            "entry": 100.0,
            "amount": 1.0,
            "remaining_amount": 1.0,
            "leverage": 10,
            "margin_used": 100.0,
            "is_shadow": True,
            "open_time": (observed_at - timedelta(minutes=5)).isoformat(),
            "last_guardian_check": observed_at.isoformat(),
            "last_guardian_check_persisted_at": observed_at.isoformat(),
            "status": status,
            "sl": 80.0,
            "tp": 0.0,
            "market_snapshot": {},
            "entry_confidence": 75.0,
            "current_confidence": 75.0,
        }

    def _run_tick(self, trade, at):
        bot = SimpleNamespace(
            lock=RLock(),
            db_lock=RLock(),
            price_lock=RLock(),
            is_running=True,
            active_trades={"TEST/USDT": trade},
            live_prices={"TESTUSDT": 100.0},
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
        with patch("core.bot_guardian.utc_now", return_value=at):
            run_guardian_loop(bot)
        return bot

    def test_skipped_trade_does_not_accrue_phantom_gap(self):
        start = utc_now() - timedelta(minutes=130)
        trade = self._trade("PARTIAL_FILL", start)
        # 45 ticks de un minuto con el trade en PARTIAL_FILL: el loop lo omite pero
        # lo mira. Hoy la observacion se sella despues de la guarda, asi que el
        # sello se queda en `start` y todo el tramo omitido se contabiliza como
        # hueco en cuanto el trade vuelve a OPEN.
        for minute in range(1, 46):
            self._run_tick(trade, start + timedelta(minutes=minute))
        self.assertNotIn("clock_offset_minutes", trade)

        trade["status"] = "OPEN"
        self._run_tick(trade, start + timedelta(minutes=46))
        # Vuelve a OPEN: no hay tiempo fantasma que descontar de las salidas.
        self.assertNotIn("clock_offset_minutes", trade)
        self.assertNotIn("recovery_gap_minutes", trade)
        self.assertNotIn("recovery_gap_count", trade)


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
                    last_guardian_check=(NOW - timedelta(minutes=2)).isoformat(),
                    last_guardian_check_persisted_at=(
                        NOW - timedelta(minutes=1)
                    ).isoformat(),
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
        # T8/R3-threshold-no-floor: antes este caso usaba 0.5 min, que es justo la
        # misconfiguracion que el suelo ahora rechaza (todo tick seria un hueco);
        # se cambia el valor por uno valido por encima del suelo.
        trade = _trade(last_guardian_check=(NOW - timedelta(minutes=20)).isoformat())
        with patch.object(Config, "EXIT_RECOVERY_GAP_MINUTES", 12.0):
            self.assertTrue(_observe_trade_clock(_bot(), "BTCUSDT", trade, NOW))
        self.assertAlmostEqual(trade["clock_offset_minutes"], 20.0, places=6)

    def test_config_keeps_a_positive_default(self):
        # PRESERVE: el default de fabrica no cambia (30 min, S6).
        from core.config.manager import Config as ManagerConfig

        self.assertGreater(float(ManagerConfig.EXIT_RECOVERY_GAP_MINUTES), 0.0)


if __name__ == "__main__":
    unittest.main()
