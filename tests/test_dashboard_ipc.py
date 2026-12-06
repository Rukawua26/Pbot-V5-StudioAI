import asyncio
import json
import os
import re
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

os.environ.setdefault("SNIPER_API_KEY", "test-key-for-tests")

import tools.dashboard as dashboard
from core import cmd_consumer, state_snapshot
from tools.dashboard import api_server
from tools.intelligence.storage import (
    ensure_intelligence_tables,
    save_advisory_snapshot,
)

DASHBOARD_HTML = (
    Path(__file__).resolve().parents[1] / "dashboard" / "static" / "index.html"
)

_LOCAL_SCRIPT_RE = re.compile(
    r"""<script\b[^>]*?\bsrc\s*=\s*(['"])(/static/[^'"]+\.js)\1""", re.IGNORECASE
)


def dashboard_client_sources():
    """Texto del cliente: `index.html` mas cada JS local que carga.

    El codigo del dashboard vive en `/static/*.js`; leer solo `index.html`
    dejaria estas aserciones sin nada que mirar.
    """
    html = DASHBOARD_HTML.read_text(encoding="utf-8")
    parts = [html]
    for match in _LOCAL_SCRIPT_RE.finditer(html):
        target = DASHBOARD_HTML.parent / match.group(2)[len("/static/") :]
        parts.append(target.read_text(encoding="utf-8"))
    return "\n".join(parts)


class _DummyBot:
    def __init__(self):
        self.balance_lock = threading.Lock()
        self.lock = threading.Lock()
        self.scanner_lock = threading.Lock()
        self.consensus_lock = threading.Lock()
        self.balance = 110.0
        self.available_balance = 95.0
        self.daily_initial_balance = 100.0
        self.active_trades = {
            "BTC/USDT": {
                "symbol": "BTC/USDT",
                "side": "BUY",
                "entry": 100.123456789,
                "size_usd": 25.0,
                "pnl": 1.234,
                "entry_confidence": 72.5,
            },
            "ETH/USDT": {
                "symbol": "ETH/USDT",
                "side": "SELL",
                "entry_price": 2000.0,
                "size": 15.0,
                "pnl_pct": -2.345,
                "confidence": 61.0,
                "is_shadow": True,
            },
        }
        self.scanner_history = [
            {
                "symbol": "BTC/USDT",
                "signal": "BUY",
                "ml_score": 72.5,
                "rsi_val": 55,
                "trend_val": "UP",
                "result": "PASS",
                "tier": "GOLD",
            }
        ]
        self.pairs_to_scan = ["BTC/USDT", "ETH/USDT"]
        self.ws_reconciliation_in_progress = True
        self.consensus_history = [
            {
                "ts": 123.0,
                "symbol": "BTC/USDT",
                "side": "BUY",
                "mode": "SHADOW",
                "prob_final": 50.0,
                "status": "BLOCKED_NEUTRAL",
                "reason": "NEUTRAL_AGENT_VOTE",
                "votes": {"G": 50.0, "MT": 50.0, "SR": 50.0},
                "weights": {},
                "risk_gate": {"ws_reconciliation_in_progress": True},
                "response_ms": 42.0,
            }
        ]
        self.is_running = False
        self.handled = []
        self.logs = []
        self.current_sentiment = ("RANGO", "yellow")
        self.db_lock = threading.Lock()
        self.brain = SimpleNamespace(
            get_stats=lambda: {
                "shadow_win_rate": 27.1,
                "real_win_rate": 33.3,
                "total_trades": 3,
                "shadow_trades": 48,
            }
        )

    def handle_command(self, action):
        self.handled.append(action)

    def log(self, message):
        self.logs.append(message)


class DashboardIpcTest(unittest.TestCase):
    def test_state_snapshot_writes_atomic_dashboard_state(self):
        bot = _DummyBot()

        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "state.json")
            with patch.object(state_snapshot, "STATE_FILE", path):
                state_snapshot._write_state_snapshot(bot)

            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)

        self.assertEqual(data["balance"], 110.0)
        self.assertEqual(data["daily_pnl_pct"], 10.0)
        self.assertEqual(data["active_trades_count"], 1)
        self.assertEqual(data["shadow_trades_count"], 1)
        self.assertEqual(data["active_trades"][0]["entry_price"], 100.12345679)
        self.assertEqual(data["active_trades"][0]["size"], 25.0)
        self.assertEqual(data["active_trades"][0]["pnl_pct"], 1.23)
        self.assertEqual(data["active_trades"][0]["confidence"], 72.5)
        self.assertEqual(data["shadow_trades"][0]["entry_price"], 2000.0)
        self.assertEqual(data["radar"][0]["symbol"], "BTC/USDT")
        self.assertIn("ETH/USDT", [item["symbol"] for item in data["radar"]])
        pending = [item for item in data["radar"] if item["symbol"] == "ETH/USDT"][0]
        self.assertEqual(pending["result"], "PENDIENTE")
        self.assertEqual(data["sentiment"], "RANGO")
        self.assertEqual(data["sentiment_color"], "yellow")
        self.assertEqual(data["telemetry"]["shadow_win_rate"], 27.1)
        self.assertEqual(data["telemetry"]["real_win_rate"], 33.3)
        self.assertTrue(data["ws_reconciliation_in_progress"])
        self.assertEqual(data["consensus"]["latest"]["reason"], "NEUTRAL_AGENT_VOTE")
        self.assertTrue(
            data["consensus"]["risk_summary"]["ws_reconciliation_in_progress"]
        )

    def test_consensus_api_reads_canonical_snapshot(self):
        payload = {
            "halt_system_active": False,
            "integrity_lock_active": False,
            "circuit_breaker_active": False,
            "is_paused": False,
            "ws_reconciliation_in_progress": True,
            "consensus": {
                "rounds": [
                    {
                        "symbol": "BTC/USDT",
                        "prob_final": 50.0,
                        "status": "BLOCKED_NEUTRAL",
                        "reason": "NEUTRAL_AGENT_VOTE",
                    }
                ],
                "risk_summary": {"ws_reconciliation_in_progress": True},
            },
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "state.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            with patch.object(api_server, "STATE_FILE", path):
                result = api_server.get_consensus(limit=50, _=None)

        self.assertEqual(result["latest"]["reason"], "NEUTRAL_AGENT_VOTE")
        self.assertTrue(result["risk_summary"]["ws_reconciliation_in_progress"])
        self.assertEqual(result["total"], 1)

    def test_command_consumer_accepts_only_dashboard_commands(self):
        bot = _DummyBot()

        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "command.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(
                    {"commands": [{"action": "/pause"}, {"action": "/dump_db"}]},
                    handle,
                )
            os.chmod(path, 0o600)

            with patch.object(cmd_consumer, "CMD_FILE", path):
                cmd_consumer.consume_command_file(bot)

            self.assertFalse(os.path.exists(path))

        self.assertEqual(bot.handled, ["/pause"])
        self.assertTrue(any("rejected" in message for message in bot.logs))

    def test_api_command_writer_rejects_non_whitelisted_command(self):
        with self.assertRaises(HTTPException) as raised:
            api_server.send_command(api_server.Command(action="/dump_db"), _=None)

        self.assertEqual(raised.exception.status_code, 400)

    def test_api_command_writer_persists_allowed_command(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(api_server, "CMD_DIR", tmpdir):
                result = api_server.send_command(
                    api_server.Command(action=" /recover_halt "), _=None
                )
                path = os.path.join(tmpdir, result["id"] + ".json")
                with open(path, encoding="utf-8") as handle:
                    data = json.load(handle)

        self.assertEqual(
            result,
            {
                "ok": True,
                "status": "queued",
                "action": "/recover_halt",
                "id": result["id"],
            },
        )
        self.assertEqual(data["commands"][0]["action"], "/recover_halt")

    def test_api_command_writer_accepts_parameterized_close_and_breakeven(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(api_server, "CMD_DIR", tmpdir):
                res1 = api_server.send_command(
                    api_server.Command(action="/close BTCUSDT"), _=None
                )
                res2 = api_server.send_command(
                    api_server.Command(action="/breakeven ETHUSDT"), _=None
                )
        self.assertEqual(
            res1,
            {
                "ok": True,
                "status": "queued",
                "action": "/close BTCUSDT",
                "id": res1["id"],
            },
        )
        self.assertEqual(
            res2,
            {
                "ok": True,
                "status": "queued",
                "action": "/breakeven ETHUSDT",
                "id": res2["id"],
            },
        )
        self.assertNotEqual(res1["id"], res2["id"])

    def test_api_trade_endpoints_dispatch_ipc_commands(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(api_server, "CMD_DIR", tmpdir):
                res = api_server.close_trade_endpoint(
                    api_server.TradeAction(symbol="BTCUSDT"), _=None
                )
        self.assertEqual(
            res,
            {
                "ok": True,
                "status": "queued",
                "action": "/close BTCUSDT",
                "id": res["id"],
            },
        )

    def test_dashboard_control_key_is_separate_from_read_key(self):
        req = type("Req", (), {"headers": {"X-API-Key": api_server.API_KEY}})()
        with patch.object(api_server, "CONTROL_API_KEY", "control-key-for-tests"):
            with self.assertRaises(HTTPException) as raised:
                api_server.verify_control_key(req)

        self.assertEqual(raised.exception.status_code, 401)

    def test_dashboard_read_cookie_authenticates_without_exposing_api_key(self):
        req = type(
            "Req",
            (),
            {
                "headers": {},
                "cookies": {
                    api_server.READ_SESSION_COOKIE: api_server.READ_SESSION_TOKEN
                },
            },
        )()

        self.assertIsNone(api_server.verify_key(req))

    def test_dashboard_index_sets_httponly_read_cookie(self):
        response = api_server.index()
        headers = [
            value.decode("latin-1")
            for key, value in response.raw_headers
            if key.decode("latin-1").lower() == "set-cookie"
        ]

        self.assertTrue(
            any(api_server.READ_SESSION_COOKIE in header for header in headers)
        )
        self.assertFalse(
            any(api_server.CONTROL_SESSION_COOKIE in header for header in headers)
        )
        self.assertTrue(any("HttpOnly" in header for header in headers))
        self.assertTrue(any("SameSite=strict" in header for header in headers))

    def test_dashboard_rejects_invalid_read_cookie(self):
        req = type(
            "Req",
            (),
            {"headers": {}, "cookies": {api_server.READ_SESSION_COOKIE: "bad-token"}},
        )()

        with self.assertRaises(HTTPException) as raised:
            api_server.verify_key(req)

        self.assertEqual(raised.exception.status_code, 401)

    def test_dashboard_rate_limit_returns_response_without_asgi_exception(self):
        async def call_next(_request):
            raise AssertionError("rate-limited request should not reach route handler")

        request = SimpleNamespace(client=SimpleNamespace(host="unit-test"), headers={})
        with (
            patch.object(api_server, "RATE_LIMIT_REQUESTS", 0),
            patch.object(api_server, "_rate_limit_state", {}),
        ):
            response = asyncio.run(api_server.security_middleware(request, call_next))

        self.assertEqual(response.status_code, 429)
        self.assertEqual(
            response.headers["retry-after"], str(api_server.RATE_LIMIT_WINDOW_SECONDS)
        )

    def test_dashboard_command_writer_rejects_unsafe_cmd_dir(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            unsafe_dir = os.path.join(tmpdir, "cmd")
            os.mkdir(unsafe_dir, 0o777)
            os.chmod(unsafe_dir, 0o777)
            with patch.object(api_server, "CMD_DIR", unsafe_dir):
                with self.assertRaises(HTTPException) as raised:
                    api_server.send_command(api_server.Command(action="/pause"), _=None)

        self.assertEqual(raised.exception.status_code, 500)

    def test_dashboard_startup_reuses_existing_localhost_server(self):
        bot = _DummyBot()

        with (
            patch.dict(os.environ, {"SNIPER_DASHBOARD_PORT": "8000"}),
            patch.object(dashboard, "_dashboard_thread", None),
            patch.object(dashboard, "_is_port_open", return_value=True),
        ):
            handle = dashboard.start_dashboard(bot)

        self.assertTrue(handle.already_running)
        self.assertEqual(handle.host, "127.0.0.1")
        self.assertEqual(handle.port, 8000)
        self.assertTrue(
            any("localhost ya disponible" in message for message in bot.logs)
        )

    def test_dashboard_startup_can_be_disabled_by_env(self):
        bot = _DummyBot()

        with (
            patch.dict(os.environ, {"SNIPER_DASHBOARD_AUTOSTART": "false"}),
            patch.object(dashboard, "_dashboard_thread", None),
        ):
            handle = dashboard.start_dashboard(bot)

        self.assertFalse(handle.enabled)
        self.assertTrue(any("deshabilitado" in message for message in bot.logs))

    def test_dashboard_exposes_intelligence_advisories_and_annotations(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "brain.db")
            ensure_intelligence_tables(db_path)
            save_advisory_snapshot(
                "shadow_real_gap",
                "Comparativa SHADOW vs REAL",
                {"shadow": {"trades": 3}, "real": {"trades": 1}},
                db_path=db_path,
            )
            with patch.object(api_server, "DB_PATH", db_path):
                advisories = api_server.get_intelligence_advisories(limit=10, _=None)

        self.assertEqual(advisories["total"], 1)
        self.assertEqual(
            advisories["advisories"][0]["advisory_type"], "shadow_real_gap"
        )

    def test_dashboard_can_trigger_intelligence_generation(self):
        with patch.object(
            api_server,
            "generate_full_intelligence_cycle",
            return_value={
                "daily_path": "reports/intelligence/daily_report.json",
                "weekly_path": "reports/intelligence/weekly_report.json",
                "advisories": [{"advisory_type": "shadow_real_gap"}],
            },
        ):
            result = api_server.generate_intelligence(_=None)

        self.assertTrue(result["ok"])
        self.assertEqual(result["advisories"], 1)

    def test_dashboard_static_includes_cockpit_tab(self):
        html = dashboard_client_sources()
        self.assertIn('data-tab="cockpit"', html)
        self.assertIn('id="cockpitCanvas1H"', html)
        self.assertIn('id="cockpitCanvas5M"', html)
        self.assertIn('id="cockpitCanvas1M"', html)
        self.assertIn('id="cockpit-badge-1h"', html)
        self.assertIn('id="cockpit-badge-5m"', html)
        self.assertIn('id="cockpit-badge-1m"', html)
        self.assertIn("loadCockpitPair", html)
        self.assertIn("refreshCockpitLive", html)

    def test_dashboard_static_includes_intelligence_tab(self):
        html = dashboard_client_sources()
        self.assertIn('data-tab="terminal"', html)
        self.assertIn('data-tab="radar"', html)
        self.assertIn('data-tab="trades"', html)

    def test_dashboard_static_uses_local_cookie_auth_without_startup_prompt(self):
        html = dashboard_client_sources()

        self.assertIn("data-theme", html)
        self.assertIn("Master Control & Risk Radar", html)

    def test_dashboard_radar_uses_viewport_height(self):
        html = dashboard_client_sources()

        self.assertIn("radar-table-wrap", html)
        self.assertIn('data-tab="radar"', html)

    def test_dashboard_radar_has_summary_filters_and_compact_reasons(self):
        html = dashboard_client_sources()

        self.assertIn('id="radar-summary"', html)
        self.assertIn('data-radar-filter="near"', html)
        self.assertIn('data-radar-filter="adx"', html)
        self.assertIn('data-radar-filter="volume"', html)
        self.assertIn("function radarMeta(e)", html)
        self.assertIn("function setRadarFilter(f)", html)
        self.assertIn('class="reason-pill"', html)


if __name__ == "__main__":
    unittest.main()
