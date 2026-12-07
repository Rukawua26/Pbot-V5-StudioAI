import unittest
from contextlib import ExitStack
from datetime import timedelta
from threading import RLock
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from config import Config
from core.time_utils import utc_now

NOW = utc_now()


def _trade(overrides=None):
    trade = {
        "symbol": "BTCUSDT",
        "side": "BUY",
        "entry": 50000.0,
        "amount": 0.001,
        "open_time": NOW.isoformat(),
        "closing_in_progress": False,
        "status": "OPEN",
        "is_shadow": False,
        "market_snapshot": {},
        "entry_confidence": 75.0,
        "mae_price": 49900.0,
        "mfe_price": 50500.0,
        "entry_atr": 100.0,
    }
    trade.update(overrides or {})
    return trade


def _bot(trade):
    return SimpleNamespace(
        lock=RLock(),
        db_lock=RLock(),
        active_trades={"BTCUSDT": trade},
        recent_closed_trades=[],
        log=MagicMock(),
        brain=SimpleNamespace(
            log_trade=MagicMock(return_value=321),
            save_active_trade_state=MagicMock(return_value=True),
            delete_active_trade_state=MagicMock(),
            finalize_confidence_exit_audit=MagicMock(),
            update_trade_context_result=MagicMock(),
            update_agent_reputation=MagicMock(),
            evolve_genetics=MagicMock(return_value=False),
            check_eureka_status=MagicMock(return_value=("UNKNOWN", {})),
            get_recent_exit_confidence_stagnation=MagicMock(return_value=None),
            update_dynamic_settings=MagicMock(),
        ),
        risk_engine=SimpleNamespace(record_trade_result=MagicMock()),
        execution=SimpleNamespace(
            close_position=MagicMock(
                return_value={"id": "close-1", "status": "closed", "filled": 0.001}
            ),
            close_due_to_degradation=MagicMock(
                return_value={"id": "deg-1", "status": "closed", "filled": 0.001}
            ),
            fetch_my_trades=MagicMock(
                return_value=[{"fee": {"currency": "USDT", "cost": 0.25}}]
            ),
        ),
        _get_market_regime=MagicMock(return_value="RANGE"),
        _update_dynamic_risk=MagicMock(),
        _check_recent_mfe_health=MagicMock(),
        confidence_stagnation_lock_active=False,
        cooldown_pairs={},
        is_paused=False,
        pause_time=None,
        integrity_lock_active=False,
        halt_system_active=False,
    )


class CloseTradeRecoveryGapTest(unittest.TestCase):
    """S2/S4/S5: a close after a monitoring gap is labelled, never renamed wrongly."""

    def _run_close(self, trade, reason, paper_mode):
        from core.trade_exit import close_trade

        bot = _bot(trade)
        patches = (
            patch("core.trade_exit.time.sleep", return_value=None),
            patch("core.trade_exit.send_telegram_msg"),
            patch("core.trade_exit.send_telegram_photo"),
            patch("core.trade_exit.set_symbol_cooldown"),
            patch("core.trade_exit.record_regime_trade"),
            patch("core.trade_exit.shadow_logger.log"),
            patch("core.trade_exit.append_execution_event"),
            patch("core.trade_exit.append_runtime_metric"),
            patch("core.trade_exit.emit_shadow_trade_closed"),
            patch("core.trade_exit._exchange_position_is_flat", return_value=True),
            patch.object(Config, "PAPER_MODE", paper_mode),
            patch.object(Config, "REGIME_TUNING_ENABLED", False),
            patch.object(Config, "TRADE_COOLDOWN_MINUTES", 60),
        )
        with ExitStack() as stack:
            for ctx in patches:
                stack.enter_context(ctx)
            close_trade(bot, "BTCUSDT", reason, 50500.0)
        bot.brain.log_trade.assert_called_once()
        return bot.brain.log_trade.call_args[0][0]

    def test_shadow_close_after_gap_is_dirty_and_relabelled(self):
        trade = _trade(
            {
                "is_shadow": True,
                "recovery_gap_minutes": 600.0,
                "clock_offset_minutes": 600.0,
            }
        )
        logged = self._run_close(trade, "Hard SL (3%)", paper_mode=True)
        self.assertEqual(logged["is_dirty"], 1)
        self.assertEqual(logged["exit_reason"], "RECOVERY_GAP")

    def test_real_close_after_gap_is_dirty_and_relabelled(self):
        # S5: the relabel must exist outside the shadow-only branch.
        trade = _trade(
            {
                "is_shadow": False,
                "recovery_gap_minutes": 600.0,
                "clock_offset_minutes": 600.0,
            }
        )
        logged = self._run_close(trade, "Hard SL (3%)", paper_mode=False)
        self.assertEqual(logged["is_dirty"], 1)
        self.assertEqual(logged["exit_reason"], "RECOVERY_GAP")

    def test_real_close_after_gap_keeps_legitimate_exit_reason(self):
        # S4: the label marks recovery context; it never invents a new cause.
        trade = _trade({"recovery_gap_minutes": 600.0, "clock_offset_minutes": 600.0})
        logged = self._run_close(trade, "TAKE_PROFIT", paper_mode=False)
        self.assertEqual(logged["is_dirty"], 1)
        self.assertEqual(logged["exit_reason"], "TAKE_PROFIT")

    def test_real_close_after_gap_keeps_time_limit_reason(self):
        trade = _trade({"recovery_gap_minutes": 90.0, "clock_offset_minutes": 90.0})
        logged = self._run_close(trade, "TIME LIMIT (12h)", paper_mode=False)
        self.assertEqual(logged["is_dirty"], 1)
        self.assertEqual(logged["exit_reason"], "TIME_LIMIT")

    def test_real_close_without_gap_is_not_dirty(self):
        # PRESERVE: freshly observed trade keeps the plain label.
        trade = _trade({"last_guardian_check": NOW.isoformat()})
        logged = self._run_close(trade, "Hard SL (3%)", paper_mode=False)
        self.assertEqual(logged["is_dirty"], 0)
        self.assertEqual(logged["exit_reason"], "HARD_SL")

    def test_shadow_legacy_stale_observation_is_still_flagged(self):
        # PRESERVE: previous shadow heuristic (old trade, no observation).
        trade = _trade(
            {"is_shadow": True, "open_time": (NOW - timedelta(hours=13)).isoformat()}
        )
        logged = self._run_close(trade, "Hard SL (3%)", paper_mode=True)
        self.assertEqual(logged["is_dirty"], 1)
        self.assertEqual(logged["exit_reason"], "RECOVERY_GAP")

    def test_real_legacy_stale_observation_is_flagged(self):
        trade = _trade({"open_time": (NOW - timedelta(hours=13)).isoformat()})
        logged = self._run_close(trade, "Hard SL (3%)", paper_mode=False)
        self.assertEqual(logged["is_dirty"], 1)
        self.assertEqual(logged["exit_reason"], "RECOVERY_GAP")

    def test_gap_detected_by_guardian_marks_the_later_close(self):
        # T2 -> T3: the guardian mutates the live trade dict that close_trade reads.
        from core.bot_guardian import _observe_trade_clock

        trade = _trade(
            {
                "last_guardian_check": (NOW - timedelta(hours=10)).isoformat(),
                "open_time": (NOW - timedelta(hours=12)).isoformat(),
            }
        )
        guardian_bot = SimpleNamespace(
            db_lock=RLock(),
            log=MagicMock(),
            brain=SimpleNamespace(save_active_trade_state=MagicMock(return_value=True)),
        )
        self.assertTrue(_observe_trade_clock(guardian_bot, "BTCUSDT", trade))
        logged = self._run_close(trade, "Hard SL (3%)", paper_mode=False)
        self.assertEqual(logged["is_dirty"], 1)
        self.assertEqual(logged["exit_reason"], "RECOVERY_GAP")

    def test_legacy_staleness_uses_recovery_gap_threshold(self):
        # A fresh last_guardian_check inside the threshold is not stale, so a long
        # trade that was actually observed keeps its plain label.
        trade = _trade(
            {
                "open_time": (NOW - timedelta(hours=13)).isoformat(),
                "last_guardian_check": (NOW - timedelta(minutes=5)).isoformat(),
            }
        )
        logged = self._run_close(trade, "Hard SL (3%)", paper_mode=False)
        self.assertEqual(logged["is_dirty"], 0)
        self.assertEqual(logged["exit_reason"], "HARD_SL")

    def test_old_gap_does_not_relabel_a_freshly_observed_stop(self):
        # T8/R3-gap-relabel-permanence + R4-002: el hueco se escribia al detectarlo
        # y nunca se limpiaba ni envejecia, asi que dias despues, con el trade
        # observado sin interrupcion, cualquier HARD_SL/UNKNOWN se renombraba a
        # RECOVERY_GAP con is_dirty=1 (SHADOW y REAL). El sello del hueco solo
        # explica un cierre dentro de la ventana de observacion posterior.
        stale_gap = {
            "open_time": (NOW - timedelta(days=4)).isoformat(),
            "last_guardian_check": NOW.isoformat(),
            "clock_offset_minutes": 600.0,
            "recovery_gap_minutes": 600.0,
            "recovery_gap_at": (NOW - timedelta(days=3)).isoformat(),
            "recovery_gap_count": 1,
        }
        for is_shadow in (False, True):
            with self.subTest(is_shadow=is_shadow):
                trade = _trade(dict(stale_gap, is_shadow=is_shadow))
                logged = self._run_close(trade, "Hard SL (3%)", paper_mode=is_shadow)
                self.assertEqual(logged["exit_reason"], "HARD_SL")
                self.assertEqual(logged["is_dirty"], 0)

        # Dentro de la ventana el contexto de recuperacion sigue etiquetando.
        fresh_gap = _trade(
            {
                "open_time": (NOW - timedelta(hours=12)).isoformat(),
                "last_guardian_check": NOW.isoformat(),
                "clock_offset_minutes": 600.0,
                "recovery_gap_minutes": 600.0,
                "recovery_gap_at": (NOW - timedelta(minutes=10)).isoformat(),
                "recovery_gap_count": 1,
            }
        )
        logged = self._run_close(fresh_gap, "Hard SL (3%)", paper_mode=False)
        self.assertEqual(logged["exit_reason"], "RECOVERY_GAP")
        self.assertEqual(logged["is_dirty"], 1)

    def test_gap_label_survives_missing_or_corrupt_last_guardian_check(self):
        # T8/R2-002+R3-003: sin sello de observacion interpretable el helper caia al
        # reloj de pared. Asi el apagado del proceso caducaba la etiqueta y un cierre
        # dentro de la ventana del hueco se quedaba como HARD_SL limpio, al contrario
        # de lo que promete el docstring (fallar del lado de marcar es seguro).
        gap_at = (NOW - timedelta(minutes=45)).isoformat()
        for reference in (None, "", "not-a-timestamp"):
            with self.subTest(reference=reference):
                trade = _trade(
                    {
                        "open_time": (NOW - timedelta(hours=10)).isoformat(),
                        "clock_offset_minutes": 45.0,
                        "recovery_gap_minutes": 45.0,
                        "recovery_gap_at": gap_at,
                        "recovery_gap_count": 1,
                    }
                )
                if reference is not None:
                    trade["last_guardian_check"] = reference
                logged = self._run_close(trade, "Hard SL (3%)", paper_mode=False)
                self.assertEqual(logged["is_dirty"], 1)
                self.assertEqual(logged["exit_reason"], "RECOVERY_GAP")

    def test_in_memory_datetimes_are_accepted_by_close_time_parsing(self):
        # T8/R3-datetime-passthrough-parse: el parseo del cierre acepta datetime en
        # memoria. Si degradara a None, el trade pareceria no observado (stale) y
        # un HARD_SL reciente se renombraria a RECOVERY_GAP.
        trade = _trade(
            {
                "open_time": NOW - timedelta(hours=13),
                "last_guardian_check": NOW - timedelta(minutes=5),
            }
        )
        logged = self._run_close(trade, "Hard SL (3%)", paper_mode=False)
        self.assertEqual(logged["exit_reason"], "HARD_SL")
        self.assertEqual(logged["is_dirty"], 0)


if __name__ == "__main__":
    unittest.main()
