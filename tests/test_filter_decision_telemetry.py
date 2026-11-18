"""Filter decisions reach JSONL without changing TTF or legacy filter results."""

import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from config import Config
from core.signals.filters import _apply_entry_filters_and_adjust_prob

# 12:00 UTC, inside the TTF session.
CLOSE_MS = 1_770_033_600_000


class FilterDecisionTelemetryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="filter-decision-")
        self.addCleanup(directory.cleanup)
        self.metrics_path = Path(directory.name) / "runtime_metrics.jsonl"
        for patcher in (
            patch.dict(os.environ, {"SNIPER_DISABLE_FILE_TELEMETRY": "0"}),
            patch.object(Config, "SHADOW_VALIDATION_ENABLED", True),
            patch.object(Config, "PAPER_MODE", True),
            patch.object(Config, "TTF_REAL_ENABLED", False),
            patch.object(Config, "TTF_REQUIRE_SESSION_FILTER", True),
            patch.object(Config, "TTF_REQUIRE_MACRO_REGIME_FILTER", True),
            patch("core.runtime_metrics.get_log_path", return_value=self.metrics_path),
            patch(
                "core.shadow_validation._campaign_identity",
                return_value={"campaign": "filter-telemetry-test"},
            ),
            patch("core.signals.filters.append_execution_event"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _bot(self, regime="RANGE"):
        return SimpleNamespace(
            _get_market_regime=lambda: regime,
            _ttf_last_signal_keys={},
            log=MagicMock(),
            brain=SimpleNamespace(
                get_genetic_params=lambda symbol: {},
                get_stats_by_trend=lambda: {},
            ),
            db_lock=RLock(),
            bootstrap_heuristic_mode=False,
            _get_shock_distance_pct=lambda frame, side: (None, None),
        )

    def _ttf_ctx(self, **overrides):
        return {
            "ttf_metrics": {"bias_1h": {"bias": "BUY"}},
            "signal_close_time": CLOSE_MS,
            **overrides,
        }

    def _apply(self, bot, ctx, side="BUY"):
        return _apply_entry_filters_and_adjust_prob(
            bot, "BTC/USDT", "BTC/USDT:USDT", None, side, 85.0, ctx, 1.0
        )

    def _records(self):
        if not self.metrics_path.exists():
            return []
        return [json.loads(line) for line in self.metrics_path.read_text().splitlines()]

    def _assert_decision(self, records, passed, reason, prob=85.0, side="BUY"):
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["metric"], "shadow_validation")
        payload = record["payload"]
        self.assertEqual(payload["event"], "filter_decision")
        self.assertEqual(payload["symbol"], "BTC/USDT")
        self.assertEqual(payload["side"], side)
        self.assertIs(payload["filter_passed"], passed)
        self.assertEqual(payload["filter_reason"], reason)
        self.assertEqual(payload["prob_final"], prob)

    def _assert_ttf_result(self, result, ctx, passed, reason, regime="RANGE"):
        self.assertEqual(result, (85.0, passed, reason, ctx))
        self.assertIs(result[3], ctx)
        self.assertEqual(
            ctx,
            {
                **self.input_ctx,
                "btc_regime": regime,
                "regime_weight": 1.0,
                "regime_reason": "TTF_PURE",
            },
        )

    def test_ttf_macro_veto_writes_one_decision_and_preserves_result(self):
        bot = self._bot(regime="BEAR_TREND")
        ctx = self._ttf_ctx()
        self.input_ctx = dict(ctx)

        result = self._apply(bot, ctx)

        self._assert_ttf_result(
            result, ctx, False, "TTF_MACRO_REGIME_BEAR", regime="BEAR_TREND"
        )
        self.assertEqual(bot._ttf_last_signal_keys, {})
        self._assert_decision(self._records(), False, "TTF_MACRO_REGIME_BEAR")

    def test_ttf_pass_writes_one_decision_and_preserves_result(self):
        bot = self._bot()
        ctx = self._ttf_ctx()
        self.input_ctx = dict(ctx)

        result = self._apply(bot, ctx)

        self._assert_ttf_result(result, ctx, True, "TTF_PASSED")
        self.assertEqual(bot._ttf_last_signal_keys, {("BTC/USDT", "BUY"): CLOSE_MS})
        self._assert_decision(self._records(), True, "TTF_PASSED")

    def test_other_ttf_exits_write_one_decision_without_consuming_signal(self):
        for reason in (
            "TTF_REAL_BLOCKED",
            "TTF_SIGNAL_IDENTITY_MISSING",
            "TTF_DUPLICATE_SIGNAL",
            "TTF_SESSION_OUTSIDE_HOURS",
            "TTF_SETUP_ALREADY_CONSUMED",
            "WAIT_NO_TRIGGER",
        ):
            with self.subTest(reason=reason):
                bot = self._bot()
                ctx = self._ttf_ctx()
                side = "BUY"
                if reason == "TTF_SIGNAL_IDENTITY_MISSING":
                    ctx.pop("signal_close_time")
                elif reason == "TTF_DUPLICATE_SIGNAL":
                    bot._ttf_last_signal_keys[("BTC/USDT", "BUY")] = CLOSE_MS
                elif reason == "TTF_SESSION_OUTSIDE_HOURS":
                    ctx["signal_close_time"] = CLOSE_MS - 9 * 3_600_000
                elif reason == "TTF_SETUP_ALREADY_CONSUMED":
                    ctx["setup_key"] = ("BTC/USDT", "BUY", 1, 2)
                elif reason == "WAIT_NO_TRIGGER":
                    side = "WAIT"
                self.input_ctx = dict(ctx)
                previous_keys = dict(bot._ttf_last_signal_keys)
                previous_records = self._records()
                with (
                    patch.object(Config, "PAPER_MODE", reason != "TTF_REAL_BLOCKED"),
                    patch(
                        "core.strategy.triple_tf.pipeline.reserve_setup",
                        return_value=False,
                    ) as reserve,
                ):
                    result = self._apply(bot, ctx, side)

                self._assert_ttf_result(result, ctx, False, reason)
                self.assertEqual(bot._ttf_last_signal_keys, previous_keys)
                if reason == "TTF_SETUP_ALREADY_CONSUMED":
                    reserve.assert_called_once_with(bot.brain, ctx["setup_key"])
                else:
                    reserve.assert_not_called()
                self._assert_decision(
                    self._records()[len(previous_records) :], False, reason, side=side
                )

    def test_telemetry_error_does_not_change_ttf_result(self):
        for regime, passed, reason in (
            ("RANGE", True, "TTF_PASSED"),
            ("BEAR_TREND", False, "TTF_MACRO_REGIME_BEAR"),
        ):
            with self.subTest(passed=passed):
                bot = self._bot(regime)
                ctx = self._ttf_ctx()
                self.input_ctx = dict(ctx)
                with patch(
                    "core.signals.filters.emit_filter_decision",
                    side_effect=RuntimeError("telemetry unavailable"),
                ) as emit:
                    result = self._apply(bot, ctx)
                self._assert_ttf_result(result, ctx, passed, reason, regime)
                emit.assert_called_once_with(
                    "BTC/USDT", "BUY", passed, reason, 85.0, ctx
                )
                self.assertIn("telemetry unavailable", bot.log.call_args.args[0])

    def test_failing_logger_during_telemetry_error_does_not_escape(self):
        logger = logging.getLogger("core.signals.filters")
        broken = MagicMock(spec=logging.Filter)
        broken.filter.side_effect = RuntimeError("filter down")
        logger.addFilter(broken)
        self.addCleanup(logger.removeFilter, broken)

        def log(message, *args, **kwargs):
            if "telemetry" in str(message):
                raise RuntimeError("logger down")

        bot = self._bot("RANGE")
        bot.log.side_effect = log
        ctx = self._ttf_ctx()
        self.input_ctx = dict(ctx)
        with (
            patch(
                "core.signals.filters.emit_filter_decision",
                side_effect=RuntimeError("telemetry unavailable"),
            ),
            patch.object(logging, "raiseExceptions", False),
        ):
            result = self._apply(bot, ctx)
        self._assert_ttf_result(result, ctx, True, "TTF_PASSED", "RANGE")

    def test_broken_log_stream_during_telemetry_error_does_not_escape(self):
        class BrokenStream:
            def write(self, _text):
                raise BrokenPipeError("stdout closed")

            def flush(self):
                raise BrokenPipeError("stdout closed")

        logger = logging.getLogger("core.signals.filters")
        handler = logging.StreamHandler(BrokenStream())
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        bot = self._bot("RANGE")
        bot.log.side_effect = RuntimeError("logger down")
        ctx = self._ttf_ctx()
        self.input_ctx = dict(ctx)
        with (
            patch(
                "core.signals.filters.emit_filter_decision",
                side_effect=RuntimeError("telemetry unavailable"),
            ),
        ):
            result = self._apply(bot, ctx)
        self._assert_ttf_result(result, ctx, True, "TTF_PASSED", "RANGE")

    def _legacy_result(self, passed):
        bot = self._bot(regime="UNKNOWN")
        ctx = {"rsi": 55.0, "adx": 25.0, "atr_pct": 0.01}
        reason = "OK" if passed else "RSI_VETO"
        with (
            patch.object(Config, "SYMBOL_BLACKLIST", []),
            patch.object(Config, "SIDE_PARITY_FILTER_ENABLED", False),
            patch.object(Config, "EMA_ALIGNMENT_FILTER_ENABLED", False),
            patch.object(Config, "MIN_ATR_PCT_FILTER_ENABLED", False),
            patch.object(Config, "BREAKOUT_WATCH_ENABLED", False),
            patch.object(Config, "GLOBAL_FEAR_GREED_FILTER_ENABLED", False),
            patch.object(Config, "GLOBAL_BTC_DOM_FILTER_ENABLED", False),
            patch(
                "core.signals.filters.Strategy.check_entry_filters",
                return_value=(passed, reason, "NORMAL", {}),
            ),
            patch("core.signals.filters.fetch_oi_delta", return_value=(None, None)),
            patch(
                "core.signals.filters.apply_cvd_filter", return_value=(85.0, True, "OK")
            ),
            patch(
                "core.signals.filters.apply_mtf_filter", return_value=(85.0, True, "OK")
            ),
        ):
            result = self._apply(bot, ctx)
        prob = 85.0 if passed else 0.0
        self.assertEqual(result, (prob, passed, reason, ctx))
        self.assertIs(result[3], ctx)
        self.assertEqual(ctx["filter_passed"], passed)
        self.assertEqual(ctx["filter_reason"], reason)
        self.assertEqual(bot.markov_decision_stats, {"missing_or_expired": 1})
        self._assert_decision(self._records(), passed, reason, prob=prob)

    def test_legacy_pass_still_writes_exactly_one_decision(self):
        self._legacy_result(True)

    def test_legacy_veto_still_writes_exactly_one_decision(self):
        self._legacy_result(False)


if __name__ == "__main__":
    unittest.main()
