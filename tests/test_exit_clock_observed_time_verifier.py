"""Independent verifier probes for exit-clock-observed-time (S1-S7).

Complements the writer's suite: exact parity matrix (S3), both consumers wired to
the offset (S1/S7), persisted-state durability (S2), and reason preservation for
every label family (S4/S5).
"""

import sqlite3
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from config import Config
from core.active_trade_store import load_active_trade_states, save_active_trade_state
from core.bot_guardian import _observe_trade_clock
from core.risk.exit_engine_v1 import ExitEngineV1
from core.time_utils import parse_datetime_utc, utc_now

NOW = utc_now()


def _legacy_bars(open_time, timeframe_minutes, now):
    """Pre-change formula, verbatim."""
    try:
        open_time = parse_datetime_utc(open_time)
    except Exception:
        return 0
    mins = max(0.0, (now - open_time).total_seconds() / 60.0)
    return int(mins // max(1, timeframe_minutes))


class S3ParityMatrixTest(unittest.TestCase):
    def test_offset_zero_equals_legacy_for_every_input(self):
        engine = ExitEngineV1()
        open_times = [NOW]
        for minutes in (
            -100000,
            -1441,
            -1440,
            -721,
            -61,
            -60,
            -59,
            -1,
            0,
            1,
            59,
            60,
            3599,
            3600,
            10000,
        ):
            open_times.append(
                NOW.replace() - __import__("datetime").timedelta(minutes=minutes)
            )
        open_times += [
            NOW.isoformat(),
            NOW.isoformat().replace("+00:00", ""),
            "1970-01-01T00:00:00+00:00",
            "9999-12-31T23:59:59+00:00",
            None,
            "",
            "   ",
            "bad-time",
            "2024-02-30T00:00:00+00:00",
            0,
            12345,
            -1.5,
            True,
            [],
            {},
            object(),
        ]
        with patch("core.risk.exit_engine_v1.utc_now", return_value=NOW):
            for open_time in open_times:
                for tf in (0, -5, 1, 2.5, 60, 240, 1440):
                    expected = _legacy_bars(open_time, tf, NOW)
                    for extra in ((), (0.0,), (0,), (-0.0,), (None,)):
                        self.assertEqual(
                            engine._bars_elapsed(open_time, tf, *extra),
                            expected,
                            msg=f"open_time={open_time!r} tf={tf} extra={extra}",
                        )


class _Spy(ExitEngineV1):
    def __init__(self):
        super().__init__()
        self.offsets = []

    def _bars_elapsed(
        self, open_time, timeframe_minutes=60, observed_offset_minutes=0.0
    ):
        self.offsets.append(observed_offset_minutes)
        return super()._bars_elapsed(
            open_time, timeframe_minutes, observed_offset_minutes
        )


class S1BothConsumersWiredTest(unittest.TestCase):
    def test_time_decay_and_flat_vol_receive_the_single_offset(self):
        from datetime import timedelta

        trade = {
            "entry": 100.0,
            "pnl": 0.1,
            "side": "BUY",
            "entry_atr": 1.0,
            "open_time": NOW - timedelta(hours=12),
            "clock_offset_minutes": 700.0,
        }
        with patch("core.risk.exit_engine_v1.utc_now", return_value=NOW):
            spy = _Spy()
            result = spy.evaluate_exit(trade, current_price=100.05, current_atr=1.0)
        self.assertEqual(result["reason"], "HOLD")
        self.assertEqual(spy.offsets, [700.0, 700.0])  # flat-vol then time-decay


class S7NoPerTickAccumulationTest(unittest.TestCase):
    def test_ten_thousand_normal_ticks_keep_offset_empty(self):
        from datetime import timedelta

        from core import bot_guardian

        open_time = NOW.isoformat()
        trade = {"symbol": "BTCUSDT", "trade_key": "BTCUSDT", "open_time": open_time}
        bot = SimpleNamespace(
            db_lock=RLock(),
            log=MagicMock(),
            brain=SimpleNamespace(save_active_trade_state=MagicMock()),
        )
        moment = NOW
        ticks = 10000
        for _ in range(ticks):
            moment += timedelta(seconds=5)
            _observe_trade_clock(bot, "BTCUSDT", trade, moment)
        self.assertNotIn("clock_offset_minutes", trade)
        self.assertEqual(trade["open_time"], open_time)
        # T8/R1-gap-overcount-after-hard-crash: antes el sello solo se persistia al
        # detectar un hueco, asi que un crash duro sobre-contaba toda la ventana no
        # persistida. Ahora se persiste con throttle: nunca por tick, y como mucho
        # una escritura por `OBSERVATION_PERSIST_MINUTES` (10000 ticks -> ~56).
        total_minutes = ticks * 5 / 60.0
        expected_max = int(total_minutes / bot_guardian.OBSERVATION_PERSIST_MINUTES) + 2
        self.assertLessEqual(bot.brain.save_active_trade_state.call_count, expected_max)
        self.assertGreaterEqual(bot.brain.save_active_trade_state.call_count, 1)


class S2GapSurvivesRestoreTest(unittest.TestCase):
    def test_gap_state_round_trips_through_active_trade_store(self):
        tmpdir = Path(tempfile.mkdtemp())
        db_path = tmpdir / "state.db"

        class Brain:
            def _get_conn(self):
                conn = sqlite3.connect(str(db_path))
                conn.row_factory = sqlite3.Row
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS active_trades_state "
                    "(symbol TEXT PRIMARY KEY, state_data TEXT)"
                )
                return conn

        trade = {
            "symbol": "BTCUSDT",
            "trade_key": "BTCUSDT",
            "open_time": NOW.isoformat(),
            "last_guardian_check": NOW.isoformat(),
        }
        bot = SimpleNamespace(
            db_lock=RLock(),
            log=MagicMock(),
            brain=SimpleNamespace(save_active_trade_state=MagicMock(return_value=True)),
        )
        with patch.object(Config, "EXIT_RECOVERY_GAP_MINUTES", 30.0):
            from datetime import timedelta

            trade["last_guardian_check"] = (NOW - timedelta(hours=12)).isoformat()
            self.assertTrue(_observe_trade_clock(bot, "BTCUSDT", trade, NOW))
        self.assertTrue(save_active_trade_state(Brain(), "BTCUSDT", trade))
        restored = load_active_trade_states(Brain())["BTCUSDT"]
        self.assertAlmostEqual(float(restored["clock_offset_minutes"]), 720.0, places=6)
        self.assertAlmostEqual(float(restored["recovery_gap_minutes"]), 720.0, places=6)


def _bot(trade):
    return SimpleNamespace(
        lock=RLock(),
        db_lock=RLock(),
        active_trades={"BTCUSDT": trade},
        recent_closed_trades=[],
        log=MagicMock(),
        brain=SimpleNamespace(
            log_trade=MagicMock(return_value=1),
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
                return_value={"id": "c", "status": "closed", "filled": 0.001}
            ),
            close_due_to_degradation=MagicMock(
                return_value={"id": "d", "status": "closed", "filled": 0.001}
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


class S4S5RealLabelMatrixTest(unittest.TestCase):
    def _close(self, reason):
        from core.trade_exit import close_trade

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
            "recovery_gap_minutes": 600.0,
            "clock_offset_minutes": 600.0,
        }
        bot = _bot(trade)
        with ExitStack() as stack:
            for ctx in (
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
                patch.object(Config, "PAPER_MODE", False),
                patch.object(Config, "REGIME_TUNING_ENABLED", False),
                patch.object(Config, "TRADE_COOLDOWN_MINUTES", 60),
            ):
                stack.enter_context(ctx)
            close_trade(bot, "BTCUSDT", reason, 50500.0)
        logged = bot.brain.log_trade.call_args[0][0]
        return logged["exit_reason"], logged["is_dirty"]

    def test_every_identified_reason_is_preserved_in_real(self):
        for reason, label in (
            ("TAKE_PROFIT", "TAKE_PROFIT"),
            ("Trailing (ATR)", "DYNAMIC_SL"),
            ("SL hit", "STOP_LOSS_VOLATILITY"),
            ("BAILOUT", "BAILOUT"),
            ("Time Limit 60m", "TIME_LIMIT"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(self._close(reason), (label, 1))

    def test_only_hard_sl_and_unknown_are_relabelled_in_real(self):
        self.assertEqual(self._close("Hard SL (3%)"), ("RECOVERY_GAP", 1))
        self.assertEqual(self._close(""), ("RECOVERY_GAP", 1))


class S4SnapshotWiringTest(unittest.TestCase):
    """T8/R1+R3 provenance helpers: el dashboard sigue consumiendolos.

    Los advisories `R1-dead-stop-provenance-helpers` y
    `R3-unused-sl-protection-helpers` quedaron abiertos porque el wiring del
    snapshot llego en un commit posterior. `core/state_snapshot.py:174-178` es el
    consumidor real de `exit_clock_offset_minutes`, `exit_recovery_gap_minutes`,
    `exit_recovery_gap_at`, `sl_exchange_order_id` y `sl_protection_source`; este
    probe fija que ninguno es codigo muerto ni se puede borrar.
    """

    FIELDS = (
        "clock_offset_minutes",
        "recovery_gap_minutes",
        "recovery_gap_at",
        "sl_exchange_order_id",
        "sl_protected_by",
    )

    def test_dashboard_snapshot_still_derives_the_exit_clock_and_sl_provenance(self):
        import json

        from core import state_snapshot
        from core.trade_helpers import SL_PROTECTION_PROCESS

        trade = {
            "symbol": "BTCUSDT",
            "side": "BUY",
            "entry": 50000.0,
            "amount": 0.001,
            "is_shadow": True,
            "open_time": NOW.isoformat(),
            "sl": 49000.0,
            "sl_exchange_order_id": "shadow-sl-abcdef",
            "clock_offset_minutes": 90.0,
            "recovery_gap_minutes": 90.0,
            "recovery_gap_at": NOW.isoformat(),
        }
        bot = SimpleNamespace(
            lock=RLock(),
            db_lock=RLock(),
            active_trades={"BTCUSDT": trade},
            balance=1000.0,
            available_balance=1000.0,
            brain=SimpleNamespace(get_stats=MagicMock(return_value={})),
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "state.json"
            with (
                patch.object(state_snapshot, "STATE_FILE", str(path)),
                patch.object(Config, "PAPER_MODE", True),
            ):
                state_snapshot._write_state_snapshot(bot)
            snapshot = json.loads(path.read_text(encoding="utf-8"))
        entries = snapshot["shadow_trades"]
        self.assertEqual(len(entries), 1)
        for field in self.FIELDS:
            self.assertIn(field, entries[0])
        self.assertEqual(entries[0]["sl_protected_by"], SL_PROTECTION_PROCESS)
        self.assertEqual(entries[0]["sl_exchange_order_id"], "shadow-sl-abcdef")
        self.assertEqual(entries[0]["recovery_gap_at"], NOW.isoformat())
        self.assertAlmostEqual(entries[0]["clock_offset_minutes"], 90.0, places=9)
        self.assertAlmostEqual(entries[0]["recovery_gap_minutes"], 90.0, places=9)


if __name__ == "__main__":
    unittest.main()
