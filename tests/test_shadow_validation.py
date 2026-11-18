import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core import shadow_validation
from tools.shadow_validation_report import build_summary, render_markdown


class ShadowValidationMetricTests(unittest.TestCase):
    def test_scan_cycle_records_observational_cost(self):
        with (
            patch.object(shadow_validation.Config, "SHADOW_VALIDATION_ENABLED", True),
            patch("core.shadow_validation.append_runtime_metric") as append_metric,
        ):
            shadow_validation.emit_scan_cycle(
                125.5, candidates=30, heavy_analysis_calls=8
            )

        payload = append_metric.call_args.args[1]
        self.assertEqual(payload["event"], "scan_cycle")
        self.assertEqual(payload["duration_ms"], 125.5)
        self.assertEqual(payload["heavy_analysis_calls"], 8)

    def test_config_snapshot_identifies_config_mode_version_and_model(self):
        bot = SimpleNamespace(
            ghost_model_type="PRO_ENSEMBLE", bootstrap_heuristic_mode=False
        )
        with (
            patch.object(shadow_validation.Config, "SHADOW_VALIDATION_ENABLED", True),
            patch.object(
                shadow_validation.Config, "SHADOW_VALIDATION_CAMPAIGN", "campaign-v2"
            ),
            patch.object(shadow_validation.Config, "PAPER_MODE", True),
            patch.dict("os.environ", {"SNIPER_CODE_VERSION": "abc123"}),
            patch("core.shadow_validation.append_runtime_metric") as append_metric,
        ):
            shadow_validation.emit_config_snapshot(bot)

        payload = append_metric.call_args.args[1]
        self.assertEqual(payload["campaign"], "campaign-v2")
        self.assertEqual(payload["code_version"], "abc123")
        self.assertEqual(payload["runtime_mode"], "PAPER")
        self.assertEqual(len(payload["run_id"]), 12)
        self.assertEqual(payload["model_type"], "PRO_ENSEMBLE")
        self.assertFalse(payload["bootstrap_heuristic_mode"])
        self.assertEqual(len(payload["config_fingerprint"]), 12)
        self.assertIn("min_risk_reward_ratio", payload["config_values"])

    def test_filter_decision_payload_is_observational(self):
        with (
            patch.object(shadow_validation.Config, "SHADOW_VALIDATION_ENABLED", True),
            patch.object(
                shadow_validation.Config, "SHADOW_VALIDATION_CAMPAIGN", "test-campaign"
            ),
            patch("core.shadow_validation.append_runtime_metric") as append_metric,
        ):
            shadow_validation.emit_filter_decision(
                "BTC/USDT",
                "BUY",
                False,
                "FEAR_10_VETO",
                72.5,
                {
                    "fear_greed_index": 10,
                    "btc_dominance": 66.5,
                    "agent_signal_override": True,
                    "agent_direction_score": 24.0,
                },
            )

        append_metric.assert_called_once()
        metric, payload = append_metric.call_args.args
        self.assertEqual(metric, "shadow_validation")
        self.assertEqual(payload["campaign"], "test-campaign")
        self.assertEqual(payload["event"], "filter_decision")
        self.assertEqual(payload["symbol"], "BTC/USDT")
        self.assertFalse(payload["filter_passed"])
        self.assertTrue(payload["agent_signal_override"])

    def test_shadow_trade_closed_only_records_shadow(self):
        with (
            patch.object(shadow_validation.Config, "SHADOW_VALIDATION_ENABLED", True),
            patch("core.shadow_validation.append_runtime_metric") as append_metric,
        ):
            shadow_validation.emit_shadow_trade_closed(
                {"symbol": "BTC/USDT", "is_shadow": False},
                "MANUAL",
                100.0,
                1.0,
                1.0,
                -0.5,
                2.0,
                "MANUAL",
            )
            shadow_validation.emit_shadow_trade_closed(
                {
                    "symbol": "ETH/USDT",
                    "side": "SELL",
                    "is_shadow": True,
                    "entry": 110.0,
                },
                "ATR_TRAILING_HIT",
                100.0,
                2.0,
                1.8,
                -0.2,
                3.5,
                "ATR_TRAILING_HIT",
                0.25,
            )

        append_metric.assert_called_once()
        payload = append_metric.call_args.args[1]
        self.assertEqual(payload["event"], "shadow_trade_closed")
        self.assertEqual(payload["symbol"], "ETH/USDT")
        self.assertEqual(payload["pnl_percent"], 1.8)
        self.assertEqual(payload["fees_usd"], 0.25)


class ShadowRecoveryGapTests(unittest.TestCase):
    def test_emitter_normalizes_open_time_without_mutating_trade(self):
        for opened in (
            "2026-09-24T23:58:21.123456+02:00",
            datetime.fromisoformat("2026-09-24T21:58:21.123456+00:00"),
            "2026-09-24T21:58:21.123456",
            None,
        ):
            with self.subTest(opened=opened):
                trade = {
                    "symbol": "XAU/USDT",
                    "is_shadow": True,
                    "open_time": opened,
                    "entry": 100,
                }
                if opened is None:
                    trade.pop("open_time")
                original = dict(trade)
                with patch(
                    "core.shadow_validation.append_shadow_validation_event"
                ) as append:
                    shadow_validation.emit_shadow_trade_closed(
                        trade, "HARD_SL", 97, -3, -3, -3, 0, "HARD_SL"
                    )
                append.assert_called_once()
                self.assertEqual(append.call_args.args[0], "shadow_trade_closed")
                payload = append.call_args.args[1]
                self.assertEqual(
                    payload["open_time"],
                    "2026-09-24T21:58:21.123456+00:00" if opened else None,
                )
                self.assertEqual(payload["exit"], 97)
                self.assertEqual(payload["pnl_usd"], -3)
                self.assertEqual(trade, original)

    def _assert_recovery_bucket(self, changes, close_ts, recovered):
        common = {
            "campaign": "recovery",
            "config_fingerprint": "fixed",
            "code_version": "v1",
            "run_id": "restart",
        }

        def record(ts, payload):
            return {
                "ts": ts,
                "metric": "shadow_validation",
                "payload": {**common, **payload},
            }

        close = {
            "event": "shadow_trade_closed",
            "trade_uid": "restored",
            "symbol": "XAU/USDT",
            "exit_reason": "HARD_SL",
            "pnl_percent": -3,
            "pnl_usd": -3,
            "fees_usd": 0.1,
            "equity_before_usd": 100,
            "equity_after_usd": 97,
            "equity_curve_source": "simulated_wallet_settlement",
            **changes,
        }
        records = [
            record(close_ts, close),
            record(
                "2026-09-25T00:15:00Z",
                {
                    "event": "shadow_trade_closed",
                    "trade_uid": "strategy",
                    "symbol": "BTC/USDT",
                    "open_time": "2026-09-25T00:06:00Z",
                    "pnl_percent": 1,
                    "pnl_usd": 1,
                    "fees_usd": 0.1,
                    "equity_before_usd": 97,
                    "equity_after_usd": 98,
                    "equity_curve_source": "simulated_wallet_settlement",
                },
            ),
            # Deliberately unordered; neither another run nor the first file row
            # defines this run's earliest selected event.
            record(
                "2026-09-24T00:00:00Z",
                {"event": "config_snapshot", "run_id": "old"},
            ),
            record("2026-09-25T00:01:00Z", {"event": "config_snapshot"}),
            record("2026-09-25T00:00:00Z", {"event": "scan_cycle"}),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "metrics.jsonl"
            path.write_text(
                "\n".join(json.dumps(row) for row in records), encoding="utf-8"
            )
            summary = build_summary(path, campaign="recovery")
        strategy = summary["shadow_trades"]
        gaps = summary["recovery_gap"]
        self.assertEqual(strategy["closed"], 1 if recovered else 2)
        self.assertEqual(strategy["total_pnl_usd"], 1 if recovered else -2)
        self.assertEqual(strategy["winrate_pct"], 100 if recovered else 50)
        self.assertEqual(strategy["expectancy_pct"], 1 if recovered else -1)
        self.assertEqual(strategy["expectancy_usd"], 1 if recovered else -1)
        self.assertEqual(strategy["profit_factor"], None if recovered else 0.3333)
        self.assertEqual(gaps["closed"], int(recovered))
        self.assertEqual(gaps["total_pnl_usd"], -3 if recovered else 0)
        self.assertEqual(gaps["symbols"], ["XAU/USDT"] if recovered else [])
        self.assertEqual(strategy["account_return_pct"], -2)
        self.assertEqual(strategy["max_drawdown_pct"], 3)
        self.assertEqual(strategy["equity_curve_status"], "COMPLETE")
        warning = "1 closes settled after a restart/recovery gap; excluded from strategy metrics"
        markdown = render_markdown(summary)
        if recovered:
            self.assertIn(warning, summary["integrity"]["warnings"])
            self.assertIn(warning, markdown)
            self.assertIn(
                "Recovery-gap closes: 1 | net PnL USD: -3.0 | symbols: XAU/USDT",
                markdown,
            )
        else:
            self.assertNotIn(warning, summary["integrity"]["warnings"])

    def test_explicit_recovery_gap_without_open_time_is_separated(self):
        self._assert_recovery_bucket(
            {"exit_reason": "RECOVERY_GAP"}, "2026-09-25T00:10:01Z", True
        )

    def test_restored_close_within_300_seconds_is_separated(self):
        for timestamp in (
            "2026-09-25T00:00:00Z",
            "2026-09-25T00:02:00Z",
            "2026-09-25T00:05:00Z",
        ):
            with self.subTest(timestamp=timestamp):
                self._assert_recovery_bucket(
                    {"open_time": "2026-09-24T23:59:59Z"}, timestamp, True
                )

    def test_restored_close_after_300_seconds_stays_in_strategy(self):
        self._assert_recovery_bucket(
            {"open_time": "2026-09-24T23:59:59Z"}, "2026-09-25T00:05:01Z", False
        )

    def test_trade_opened_in_same_run_stays_in_strategy(self):
        for opened in ("2026-09-25T00:00:00Z", "2026-09-25T00:01:00Z"):
            with self.subTest(opened=opened):
                self._assert_recovery_bucket(
                    {"open_time": opened}, "2026-09-25T00:02:00Z", False
                )

    def test_legacy_close_without_open_time_stays_in_strategy(self):
        self._assert_recovery_bucket({}, "2026-09-25T00:02:00Z", False)

    def test_missing_run_id_or_invalid_open_time_is_not_inferred(self):
        for changes in (
            {"open_time": "invalid"},
            {"open_time": "2026-09-24T23:59:59Z", "run_id": None},
        ):
            with self.subTest(changes=changes):
                self._assert_recovery_bucket(changes, "2026-09-25T00:02:00Z", False)


class ShadowTradeIdentityTests(unittest.TestCase):
    def test_no_identity_is_claimed_without_order_id_or_open_time(self):
        trade = {
            "symbol": "XRP/USDT",
            "trade_key": "XRP/USDT",
            "side": "BUY",
            "is_shadow": True,
            "entry": 2.0,
        }
        with (
            patch.object(shadow_validation.Config, "SHADOW_VALIDATION_ENABLED", True),
            patch("core.shadow_validation.append_runtime_metric") as append,
        ):
            for _ in range(2):
                shadow_validation.emit_shadow_trade_closed(
                    dict(trade), "MANUAL", 3, 1, 1, -0.5, 2, "MANUAL"
                )
        payloads = [call.args[1] for call in append.call_args_list]
        self.assertEqual([p.get("trade_uid") for p in payloads], ["", ""])

    def test_emitted_identity_survives_reemission_and_state_reload(self):
        for order_id in ("entry-order-1", None):
            with self.subTest(order_id=order_id):
                trade = {
                    "symbol": "XRP/USDT",
                    "trade_key": "XRP/USDT",
                    "side": "BUY",
                    "is_shadow": True,
                    "entry": 2,
                    "open_time": "2026-09-24T21:58:21.123456+00:00",
                    "entry_client_order_id": order_id,
                }
                original = dict(trade)
                reloaded = {
                    **trade,
                    "entry": 2.0,
                    "open_time": datetime.fromisoformat(trade["open_time"]),
                }
                distinct = {
                    **trade,
                    "entry_client_order_id": "entry-order-2" if order_id else None,
                    "open_time": "2026-09-24T21:58:21.123457+00:00",
                }
                with (
                    patch.object(
                        shadow_validation.Config, "SHADOW_VALIDATION_ENABLED", True
                    ),
                    patch("core.shadow_validation.append_runtime_metric") as append,
                ):
                    for item in (trade, reloaded, distinct):
                        shadow_validation.emit_shadow_trade_closed(
                            item, "MANUAL", 3, 1, 1, -0.5, 2, "MANUAL"
                        )

                self.assertEqual(trade, original)
                self.assertEqual(append.call_count, 3)
                payloads = [call.args[1] for call in append.call_args_list]
                uid = payloads[0].get("trade_uid")
                self.assertTrue(uid)
                self.assertNotEqual(uid, trade["symbol"])
                self.assertEqual(uid, payloads[1].get("trade_uid"))
                self.assertNotEqual(uid, payloads[2].get("trade_uid"))
                for payload, item in zip(payloads, (trade, reloaded, distinct)):
                    self.assertEqual(
                        payload["trade_instance_id"],
                        item["entry_client_order_id"] or item["trade_key"],
                    )
                records = [
                    {
                        "ts": ts,
                        "metric": "shadow_validation",
                        "payload": payload,
                    }
                    for ts, payload in zip(
                        (
                            "2026-09-24T22:00:00+00:00",
                            "2026-09-26T23:01:00+00:00",
                            "2026-09-24T22:00:01+00:00",
                        ),
                        payloads,
                    )
                ]
                records[1]["payload"].update(
                    entry=2.0, exit=3.0, pnl_usd=1.0, pnl_percent=1.0
                )
                records.insert(
                    0,
                    {
                        "ts": "2026-09-24T21:00:00+00:00",
                        "metric": "shadow_validation",
                        "payload": {**payloads[0], "event": "config_snapshot"},
                    },
                )
                with tempfile.TemporaryDirectory() as tmpdir:
                    path = Path(tmpdir) / "runtime_metrics.jsonl"
                    path.write_text(
                        "\n".join(json.dumps(record) for record in records),
                        encoding="utf-8",
                    )
                    summary = build_summary(path)
                self.assertEqual(summary["shadow_trades"]["closed"], 2)
                self.assertEqual(summary["shadow_trades"]["total_pnl_usd"], 2.0)
                self.assertEqual(summary["integrity"]["duplicate_trade_events"], 1)

    def _assert_closes(self, payloads, closed, pnl, legacy=0, reverse=True):
        if reverse:
            self._assert_closes(
                list(reversed(payloads)), closed, pnl, legacy, reverse=False
            )
        payload = {
            "event": "shadow_trade_closed",
            "symbol": "XRP/USDT",
            "side": "BUY",
            "trade_uid": "",
            "entry": 2,
            "exit": 3,
            "pnl_usd": 1,
            "pnl_percent": 1,
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "runtime_metrics.jsonl"
            path.write_text(
                "\n".join(
                    json.dumps(
                        {
                            "ts": item.get(
                                "_event_ts", f"2026-09-24T22:{index:02d}:00+00:00"
                            ),
                            "metric": "shadow_validation",
                            "payload": {**payload, **item},
                        }
                    )
                    for index, item in enumerate(payloads)
                ),
                encoding="utf-8",
            )
            summary = build_summary(path)
        self.assertEqual(summary["shadow_trades"]["closed"], closed)
        self.assertEqual(summary["shadow_trades"]["total_pnl_usd"], pnl)
        self.assertEqual(
            summary["integrity"]["duplicate_trade_events"], len(payloads) - closed
        )
        self.assertEqual(summary["integrity"]["legacy_trade_events"], legacy)
        warning = f"{legacy} legacy close events without trade_uid: duplicates cannot be detected"
        if legacy:
            self.assertIn(warning, summary["integrity"]["warnings"])
            self.assertIn(warning, render_markdown(summary))
        else:
            self.assertFalse(
                any(
                    "legacy close events" in w for w in summary["integrity"]["warnings"]
                )
            )

    def test_report_deduplicates_identical_uids_only(self):
        self._assert_closes([{"trade_uid": "a"}, {"trade_uid": "a"}], 1, 1.0)
        self._assert_closes(
            [
                {"trade_uid": "a"},
                {
                    "trade_uid": "a",
                    "symbol": "BTC/USDT",
                    "entry_client_order_id": "different-order",
                    "entry": 100,
                    "exit": 200,
                    "pnl_usd": 9,
                    "_event_ts": "2026-09-28T00:00:00+00:00",
                },
            ],
            1,
            1.0,
            reverse=False,
        )

    def test_report_distinct_uids_never_merge(self):
        common = {
            "trade_instance_id": "k1",
            "entry_client_order_id": "k1",
            "trade_key": "k1",
            "_event_ts": "2026-09-24T22:00:00+00:00",
        }
        for uid in ("b", "entry:a", " a", "A"):
            with self.subTest(uid=uid):
                self._assert_closes(
                    [{**common, "trade_uid": "a"}, {**common, "trade_uid": uid}],
                    2,
                    2.0,
                )

    def test_report_counts_identical_legacy_events_and_warns(self):
        for uid in (None, ""):
            for field in ("trade_instance_id", "entry_client_order_id", "trade_key"):
                with self.subTest(uid=uid, field=field):
                    legacy = {
                        "trade_uid": uid,
                        field: "entry:k1",
                        "_event_ts": "2026-09-24T22:00:00+00:00",
                    }
                    self._assert_closes([legacy, legacy], 2, 2.0, legacy=2)
        self._assert_closes([{}, {}], 2, 2.0, legacy=2)

    def test_report_never_cross_matches_legacy_and_uid_events(self):
        for field in ("trade_instance_id", "entry_client_order_id", "trade_key"):
            with self.subTest(field=field):
                legacy = {field: "entry:k1"}
                self._assert_closes(
                    [legacy, {**legacy, "trade_uid": "entry:k1"}, legacy],
                    3,
                    3.0,
                    legacy=2,
                )


class ShadowValidationReportTests(unittest.TestCase):
    def test_report_aggregates_equivalent_runs_in_same_campaign_identity(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "runtime_metrics.jsonl"
            records = [
                {
                    "ts": f"2026-09-08T00:0{index}:00+00:00",
                    "metric": "shadow_validation",
                    "payload": {
                        "campaign": "continuous",
                        "config_fingerprint": "same-config",
                        "code_version": "same-code",
                        "model_type": "OFF",
                        "bootstrap_heuristic_mode": True,
                        "runtime_mode": "PAPER",
                        "run_id": run_id,
                        "event": "shadow_trade_closed",
                        "trade_key": f"trade-{index}",
                        "pnl_percent": 1.0,
                        "pnl_usd": 0.1,
                        "fees_usd": 0.01,
                    },
                }
                for index, run_id in enumerate(("run-a", "run-b"))
            ]
            path.write_text(
                "\n".join(json.dumps(record) for record in records), encoding="utf-8"
            )

            summary = build_summary(path)

        self.assertFalse(summary["integrity"]["mixed_identities"])
        self.assertEqual(summary["integrity"]["runs"], 2)
        self.assertEqual(summary["selection"]["run_count"], 2)
        self.assertEqual(summary["shadow_trades"]["closed"], 2)
        self.assertEqual(len(summary["segments"]), 1)

    def test_report_deduplicates_repeated_trade_close_events(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "runtime_metrics.jsonl"
            records = [
                {
                    "ts": "2026-09-07T00:00:00+00:00",
                    "metric": "shadow_validation",
                    "payload": {
                        "campaign": "dedupe",
                        "config_fingerprint": "fixed",
                        "code_version": "code-4",
                        "event": "shadow_trade_closed",
                        "trade_uid": "duplicate-order-1",
                        "trade_key": "BTC/USDT|BUY|1",
                        "pnl_percent": 1.0,
                        "pnl_usd": 0.1,
                        "fees_usd": 0.01,
                    },
                }
                for index in range(2)
            ]
            path.write_text(
                "\n".join(json.dumps(record) for record in records), encoding="utf-8"
            )

            summary = build_summary(path)

        self.assertEqual(summary["shadow_trades"]["closed"], 1)
        self.assertEqual(summary["shadow_trades"]["total_pnl_usd"], 0.1)
        self.assertEqual(summary["integrity"]["duplicate_trade_events"], 1)

    def test_invalid_trade_results_do_not_satisfy_minimum_sample(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "runtime_metrics.jsonl"
            records = [
                {
                    "ts": f"2026-09-05T00:{index:02d}:00+00:00",
                    "metric": "shadow_validation",
                    "payload": {
                        "campaign": "invalid-results",
                        "config_fingerprint": "fixed",
                        "code_version": "code-3",
                        "event": "shadow_trade_closed",
                        "pnl_percent": "not-a-number",
                    },
                }
                for index in range(20)
            ]
            path.write_text(
                "\n".join(json.dumps(record) for record in records), encoding="utf-8"
            )

            summary = build_summary(path)

        self.assertEqual(summary["shadow_trades"]["closed"], 0)
        self.assertEqual(summary["conclusion"], "INSUFFICIENT_SAMPLE")

    def test_report_identifies_negative_expectancy_with_sufficient_sample(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "runtime_metrics.jsonl"
            records = [
                {
                    "ts": f"2026-09-04T00:{index:02d}:00+00:00",
                    "metric": "shadow_validation",
                    "payload": {
                        "campaign": "negative-edge",
                        "config_fingerprint": "fixed",
                        "code_version": "code-2",
                        "model_type": "OFF",
                        "bootstrap_heuristic_mode": True,
                        "event": "shadow_trade_closed",
                        "pnl_percent": -1.0,
                        "pnl_usd": -0.1,
                        "fees_usd": 0.01,
                    },
                }
                for index in range(20)
            ]
            path.write_text(
                "\n".join(json.dumps(record) for record in records), encoding="utf-8"
            )

            summary = build_summary(path)

        self.assertEqual(summary["conclusion"], "NEGATIVE_TRADE_EXPECTANCY")

    def test_report_selects_latest_identity_instead_of_mixing_campaigns(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "runtime_metrics.jsonl"
            records = [
                {
                    "ts": "2026-09-01T00:00:00+00:00",
                    "metric": "shadow_validation",
                    "payload": {
                        "campaign": "baseline",
                        "config_fingerprint": "old-config",
                        "code_version": "old-code",
                        "model_type": "OFF",
                        "bootstrap_heuristic_mode": True,
                        "event": "shadow_trade_closed",
                        "pnl_percent": 50.0,
                        "pnl_usd": 50.0,
                        "fees_usd": 1.0,
                    },
                },
                {
                    "ts": "2026-09-02T00:00:00+00:00",
                    "metric": "shadow_validation",
                    "payload": {
                        "campaign": "baseline",
                        "config_fingerprint": "new-config",
                        "code_version": "new-code",
                        "model_type": "RF",
                        "bootstrap_heuristic_mode": False,
                        "event": "shadow_trade_closed",
                        "pnl_percent": -10.0,
                        "pnl_usd": -2.0,
                        "fees_usd": 0.2,
                    },
                },
            ]
            path.write_text(
                "\n".join(json.dumps(record) for record in records), encoding="utf-8"
            )

            summary = build_summary(path)

        self.assertTrue(summary["integrity"]["mixed_identities"])
        self.assertEqual(len(summary["segments"]), 2)
        self.assertEqual(summary["selection"]["config_fingerprint"], "new-config")
        self.assertEqual(summary["shadow_trades"]["closed"], 1)
        self.assertEqual(summary["shadow_trades"]["total_pnl_usd"], -2.0)
        self.assertIsNone(summary["shadow_trades"]["account_return_pct"])

    def test_report_computes_compounded_return_drawdown_and_profit_factor(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "runtime_metrics.jsonl"
            records = []
            for index, result in enumerate((10.0, -10.0)):
                records.append(
                    {
                        "ts": f"2026-09-03T00:0{index}:00+00:00",
                        "metric": "shadow_validation",
                        "payload": {
                            "campaign": "economics",
                            "config_fingerprint": "same-config",
                            "code_version": "code-1",
                            "model_type": "OFF",
                            "bootstrap_heuristic_mode": True,
                            "event": "shadow_trade_closed",
                            "pnl_percent": result,
                            "pnl_usd": result,
                            "fees_usd": 0.1,
                            "mae_percent": -2.0,
                            "mfe_percent": 3.0,
                            "side": "BUY",
                            "market_regime": "RANGE",
                        },
                    }
                )
            records.append(
                {
                    "ts": "2026-09-03T00:03:00+00:00",
                    "metric": "shadow_validation",
                    "payload": {
                        "campaign": "economics",
                        "config_fingerprint": "same-config",
                        "code_version": "code-1",
                        "model_type": "OFF",
                        "bootstrap_heuristic_mode": True,
                        "event": "scan_cycle",
                        "duration_ms": 250.0,
                        "heavy_analysis_calls": 6,
                    },
                }
            )
            records.extend(
                [
                    {
                        "ts": "2026-09-03T00:04:00+00:00",
                        "metric": "shadow_validation",
                        "payload": {
                            "campaign": "economics",
                            "config_fingerprint": "same-config",
                            "code_version": "code-1",
                            "model_type": "OFF",
                            "bootstrap_heuristic_mode": True,
                            "event": "filter_decision",
                            "filter_passed": False,
                            "filter_reason": reason,
                        },
                    }
                    for reason in (
                        "SHOCK DEMASIADO CERCA (0.01% < 0.20%)",
                        "SHOCK DEMASIADO CERCA (0.09% < 0.20%)",
                    )
                ]
            )
            path.write_text(
                "\n".join(json.dumps(record) for record in records), encoding="utf-8"
            )

            summary = build_summary(path)
            trades = summary["shadow_trades"]

        self.assertEqual(trades["profit_factor"], 1.0)
        self.assertIsNone(trades["account_return_pct"])
        self.assertIsNone(trades["max_drawdown_pct"])
        self.assertEqual(trades["fees_usd"], 0.2)
        self.assertEqual(trades["by_regime"], {"RANGE": 2})
        self.assertEqual(summary["operations"]["scan_cycle_avg_latency_ms"], 250.0)
        self.assertEqual(summary["operations"]["heavy_analysis_calls_per_cycle"], 6.0)
        self.assertEqual(
            summary["filters"]["veto_reasons"], {"SHOCK DEMASIADO CERCA": 2}
        )

    def test_report_orders_equity_snapshots_and_computes_account_metrics(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "runtime_metrics.jsonl"
            common = {
                "campaign": "equity",
                "config_fingerprint": "same-config",
                "code_version": "code-equity",
                "model_type": "OFF",
                "bootstrap_heuristic_mode": True,
                "event": "shadow_trade_closed",
                "fees_usd": 0.1,
            }
            records = [
                {
                    "ts": "2026-09-06T00:02:00+00:00",
                    "metric": "shadow_validation",
                    "payload": {
                        **common,
                        "trade_key": "second",
                        "pnl_percent": -10.0,
                        "pnl_usd": -11.0,
                        "equity_before_usd": 110.0,
                        "equity_after_usd": 99.0,
                        "equity_curve_source": "simulated_wallet_settlement",
                    },
                },
                {
                    "ts": "2026-09-06T00:01:00+00:00",
                    "metric": "shadow_validation",
                    "payload": {
                        **common,
                        "trade_key": "first",
                        "pnl_percent": 10.0,
                        "pnl_usd": 10.0,
                        "equity_before_usd": 100.0,
                        "equity_after_usd": 110.0,
                        "equity_curve_source": "simulated_wallet_settlement",
                    },
                },
            ]
            path.write_text(
                "\n".join(json.dumps(record) for record in records), encoding="utf-8"
            )

            trades = build_summary(path)["shadow_trades"]

        self.assertEqual(trades["account_return_pct"], -1.0)
        self.assertEqual(trades["max_drawdown_pct"], 10.0)
        self.assertEqual(trades["equity_curve_source"], "simulated_wallet_settlement")

    def test_report_summarizes_runtime_metrics(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "runtime_metrics.jsonl"
            records = [
                {
                    "metric": "shadow_validation",
                    "payload": {
                        "event": "filter_decision",
                        "filter_passed": False,
                        "filter_reason": "FEAR_10_VETO",
                        "agent_signal_override": True,
                    },
                },
                {
                    "metric": "shadow_validation",
                    "payload": {
                        "event": "filter_decision",
                        "filter_passed": True,
                        "macro_boost_reason": "BTC_DOM=66.5%",
                    },
                },
                {
                    "metric": "shadow_validation",
                    "payload": {
                        "event": "shadow_trade_closed",
                        "entry_client_order_id": "order-1",
                        "trade_key": "BTC/USDT|BUY|1",
                        "pnl_percent": 2.0,
                        "pnl_usd": 1.2,
                        "mae_percent": -0.5,
                        "mfe_percent": 3.0,
                    },
                },
                {
                    "metric": "shadow_validation",
                    "payload": {
                        "event": "shadow_trade_closed",
                        "entry_client_order_id": "order-2",
                        "trade_key": "ETH/USDT|SELL|2",
                        "pnl_percent": -1.0,
                        "pnl_usd": -0.8,
                        "mae_percent": -1.5,
                        "mfe_percent": 0.7,
                    },
                },
                {
                    "metric": "shadow_validation",
                    "payload": {
                        "event": "fvg_cycle",
                        "new_gaps": 3,
                        "active_total": 5,
                        "status_counts": {"ACTIVE": 4, "FILLED": 1},
                    },
                },
            ]
            path.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")

            summary = build_summary(path)

        self.assertEqual(summary["filters"]["total"], 2)
        self.assertEqual(summary["filters"]["veto_rate_pct"], 50.0)
        self.assertEqual(summary["filters"]["macro_vetoes"], 1)
        self.assertEqual(summary["filters"]["macro_boosts"], 1)
        self.assertEqual(summary["filters"]["agent_override_rate_pct"], 50.0)
        self.assertEqual(summary["shadow_trades"]["closed"], 2)
        self.assertEqual(summary["shadow_trades"]["winrate_pct"], 50.0)
        self.assertEqual(summary["shadow_trades"]["total_pnl_usd"], 0.4)
        self.assertEqual(summary["fvg"]["new_gaps"], 3)
        self.assertIn("SHADOW Validation Report", render_markdown(summary))


if __name__ == "__main__":
    unittest.main()
