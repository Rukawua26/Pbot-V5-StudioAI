"""Independent verifier probes for T6/T7 of exit-clock-observed-time.

S3: the guardian Time Limit takes the pre-change decision (reason text and price
included) for absent, zero, negative, non-numeric, NaN and infinite offsets.
S1: a restored position with a recorded gap is not closed on the first tick,
while genuinely observed time over the limit still closes.
S6/T7: a non-positive or non-numeric EXIT_RECOVERY_GAP_MINUTES never turns a
normal tick into a gap, and both consumers of the threshold agree.
"""

import itertools
import unittest
from contextlib import ExitStack
from datetime import timedelta
from threading import RLock
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from config import Config
from core.bot_guardian import _observe_trade_clock, run_guardian_loop
from core.time_utils import utc_now
from core.trade_helpers import (
    EXIT_RECOVERY_GAP_FALLBACK_MINUTES,
    EXIT_RECOVERY_GAP_MIN_MINUTES,
    exit_clock_offset_minutes,
    exit_recovery_gap_threshold_minutes,
)

MAX = 60
NOW = utc_now()
ABSENT = object()


def _legacy_decision(duration_mins, pnl, price):
    """The Time Limit block as it was before T6, verbatim."""
    if duration_mins >= MAX:
        if pnl <= 0 or duration_mins >= MAX * 2:
            reason = f"Time Limit {MAX}m{' (Force)' if pnl > 0 else ''}"
            return ("close", reason, price)
        return ("warn", None, None)
    return ("none", None, None)


def _run_guardian(age_minutes, price, offset, gap_minutes=None):
    trade = {
        "symbol": "TEST/USDT",
        "trade_key": "TEST/USDT",
        "side": "BUY",
        "entry": 100.0,
        "amount": 1.0,
        "leverage": 10,
        "margin_used": 100.0,
        "is_shadow": True,
        "open_time": (NOW - timedelta(minutes=age_minutes)).isoformat(),
        "last_guardian_check": (
            (NOW - timedelta(minutes=gap_minutes)).isoformat()
            if gap_minutes is not None
            else NOW.isoformat()
        ),
        "status": "OPEN",
        "sl": 80.0,
        "tp": 0.0,
        "market_snapshot": {},
        "entry_confidence": 75.0,
        "current_confidence": 75.0,
    }
    if offset is not ABSENT:
        trade["clock_offset_minutes"] = offset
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
    with ExitStack() as stack:
        for name, value in {
            "PAPER_MODE": False,
            "VIRTUAL_FEE": 0.001,
            "EXIT_ENGINE_V1_ENABLED": True,
            "TP1_ENABLED": False,
            "TP2_ENABLED": False,
            "TRAIL_AFTER_TP1": False,
            "MAX_TRADE_DURATION_MINUTES": MAX,
            "ATR_TP1_MULTIPLIER": 2.0,
            "TRAILING_ACTIVATION_PNL": 2.0,
            "EXIT_RECOVERY_GAP_MINUTES": 30.0,
        }.items():
            stack.enter_context(patch.object(Config, name, value, create=True))
        stack.enter_context(patch("core.bot_guardian.time.sleep"))
        stack.enter_context(patch("core.bot_guardian.append_runtime_metric"))
        stack.enter_context(patch("core.bot_guardian.utc_now", return_value=NOW))
        run_guardian_loop(bot)
    assert bot._guardian_stats["loops"] == 1, bot._guardian_stats
    if bot.close_trade.called:
        args = bot.close_trade.call_args[0]
        return ("close", args[1], args[2]), trade
    if trade.get("time_limit_warning"):
        return ("warn", None, None), trade
    return ("none", None, None), trade


class S3TimeLimitParityTest(unittest.TestCase):
    """S3/T6: no offset, zero offset or a corrupt offset keeps the old decision."""

    AGES = (
        0,
        1,
        30,
        59.5,
        59.9,
        60.0,
        60.1,
        61,
        119.5,
        119.9,
        120.0,
        120.1,
        240,
        720,
    )
    PRICES = (100.5, 99.9)  # PnL > 0 selects "(Force)", PnL < 0 does not
    OFFSETS = (
        ABSENT,
        0,
        0.0,
        -0.0,
        None,
        -5000.0,
        "junk",
        float("nan"),
        float("inf"),
        float("-inf"),
        "",
    )

    def test_corrupt_or_zero_offset_matches_the_pre_change_block(self):
        for age, price, offset in itertools.product(
            self.AGES, self.PRICES, self.OFFSETS
        ):
            with self.subTest(age=age, price=price, offset=offset):
                observed, trade = _run_guardian(age, price, offset)
                self.assertEqual(observed, _legacy_decision(age, trade["pnl"], price))


class S1ObservedTimeLimitTest(unittest.TestCase):
    """S1/T6: shutdown time does not close a restored position by Time Limit."""

    def test_restored_after_gap_is_not_closed_on_the_first_tick(self):
        observed, trade = _run_guardian(720, 99.9, ABSENT, gap_minutes=720)
        self.assertEqual(observed, ("none", None, None))
        self.assertNotIn("time_limit_warning", trade)
        self.assertAlmostEqual(exit_clock_offset_minutes(trade), 720.0, delta=1.0)

    def test_observed_time_over_the_limit_still_closes(self):
        observed, _ = _run_guardian(700, 99.9, 630.0)
        self.assertEqual(observed, ("close", f"Time Limit {MAX}m", 99.9))

    def test_offset_is_the_single_scalar_written_by_the_observer(self):
        trade = {
            "symbol": "BTCUSDT",
            "trade_key": "BTCUSDT",
            "open_time": (NOW - timedelta(hours=12)).isoformat(),
            "last_guardian_check": (NOW - timedelta(hours=12)).isoformat(),
        }
        bot = SimpleNamespace(
            db_lock=RLock(),
            log=MagicMock(),
            brain=SimpleNamespace(save_active_trade_state=MagicMock(return_value=True)),
        )
        with patch.object(Config, "EXIT_RECOVERY_GAP_MINUTES", 30.0):
            self.assertTrue(_observe_trade_clock(bot, "BTCUSDT", trade, NOW))
        self.assertEqual(
            set(k for k in trade if "clock" in k), {"clock_offset_minutes"}
        )
        self.assertEqual(exit_clock_offset_minutes(trade), 720.0)

    def test_sanitized_offset_never_makes_duration_negative(self):
        for offset in (float("inf"), float("nan"), -5000.0, "junk", None):
            with self.subTest(offset=offset):
                observed, _ = _run_guardian(60, 99.9, offset)
                self.assertEqual(observed, ("close", f"Time Limit {MAX}m", 99.9))

    def test_absent_or_corrupt_baseline_never_closes_early(self):
        for last_check in (None, "", "junk"):
            with self.subTest(last_check=last_check):
                trade = {
                    "symbol": "BTCUSDT",
                    "trade_key": "BTCUSDT",
                    "open_time": (NOW - timedelta(hours=12)).isoformat(),
                }
                if last_check is not None:
                    trade["last_guardian_check"] = last_check
                bot = SimpleNamespace(
                    db_lock=RLock(),
                    log=MagicMock(),
                    brain=SimpleNamespace(save_active_trade_state=MagicMock()),
                )
                with patch.object(Config, "EXIT_RECOVERY_GAP_MINUTES", 30.0):
                    _observe_trade_clock(bot, "BTCUSDT", trade, NOW)
                self.assertEqual(720.0 - exit_clock_offset_minutes(trade), 0.0)


class S6T7ThresholdSanitizationTest(unittest.TestCase):
    """S6/T7: an invalid threshold cannot poison the observed clock."""

    INVALID = (
        0,
        0.0,
        -0.0,
        -1,
        -30.0,
        -1e-9,
        "0",
        "junk",
        "",
        None,
        [],
        float("nan"),
        float("inf"),
        float("-inf"),
    )
    VALID = (5, 29.9, 30, 60, 1440, "45", 1e6)

    def test_thresholds_below_the_floor_are_raised(self):
        """Un umbral positivo pero menor que el suelo convierte cada tick en hueco (R3/R4-003)."""
        for configured in (0.5, 1, 4.9):
            with self.subTest(configured=configured):
                self.assertEqual(
                    exit_recovery_gap_threshold_minutes(configured),
                    EXIT_RECOVERY_GAP_MIN_MINUTES,
                )

    def test_sanitizer_table(self):
        for configured in self.INVALID:
            with self.subTest(configured=configured):
                self.assertEqual(
                    exit_recovery_gap_threshold_minutes(configured),
                    EXIT_RECOVERY_GAP_FALLBACK_MINUTES,
                )
        for configured in self.VALID:
            with self.subTest(configured=configured):
                self.assertEqual(
                    exit_recovery_gap_threshold_minutes(configured), float(configured)
                )

    def test_fallback_matches_the_config_default(self):
        self.assertEqual(
            EXIT_RECOVERY_GAP_FALLBACK_MINUTES, float(Config.EXIT_RECOVERY_GAP_MINUTES)
        )

    def test_normal_tick_is_never_a_gap_and_offset_is_never_inflated(self):
        for configured in self.INVALID + self.VALID:
            with self.subTest(configured=configured):
                trade = {
                    "symbol": "BTCUSDT",
                    "trade_key": "BTCUSDT",
                    "open_time": (NOW - timedelta(hours=12)).isoformat(),
                    "last_guardian_check": (NOW - timedelta(minutes=2)).isoformat(),
                }
                bot = SimpleNamespace(
                    db_lock=RLock(),
                    log=MagicMock(),
                    brain=SimpleNamespace(save_active_trade_state=MagicMock()),
                )
                with patch.object(
                    Config, "EXIT_RECOVERY_GAP_MINUTES", configured, create=True
                ):
                    is_gap = _observe_trade_clock(bot, "BTCUSDT", trade, NOW)
                expected = exit_recovery_gap_threshold_minutes(configured) < 2.0
                self.assertEqual(is_gap, expected)
                self.assertLessEqual(
                    exit_clock_offset_minutes(trade), 2.0 if expected else 0.0
                )

    def test_both_consumers_resolve_the_same_threshold(self):
        import inspect

        from core import trade_exit

        self.assertIn(
            "exit_recovery_gap_threshold_minutes(",
            inspect.getsource(trade_exit.close_trade),
        )
        self.assertNotIn(
            "float(Config.EXIT_RECOVERY_GAP_MINUTES)",
            inspect.getsource(trade_exit.close_trade),
        )


if __name__ == "__main__":
    unittest.main()
