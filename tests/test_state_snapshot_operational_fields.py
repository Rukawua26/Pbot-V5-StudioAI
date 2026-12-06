"""Snapshot operativo por trade: recuperacion (S4) y proteccion (S3).

Contrato fijado por `odd/tasks/dashboard-operational-view.md` (T2): el snapshot
proyecta datos que ya viven en memoria sobre el trade, sin cambiar la forma de
`/api/v1/state` para el resto de los campos.
"""

import json
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core import state_snapshot
from config import Config

# Claves por trade ANTES de T2. Cualquier alta/baja aca es una regresion.
PRE_EXISTING_TRADE_KEYS = {
    "symbol",
    "side",
    "entry_price",
    "current_price",
    "sl",
    "tp",
    "size",
    "amount",
    "pnl_pct",
    "pnl_usd",
    "peak_pnl",
    "confidence",
    "leverage",
    "duration_s",
    "status",
    "is_shadow",
}

OPERATIONAL_TRADE_KEYS = {
    "clock_offset_minutes",
    "recovery_gap_minutes",
    "recovery_gap_at",
    "sl_exchange_order_id",
    "sl_protected_by",
}

# Whitelist completa por trade que exige T2: lo previo + lo operativo, nada mas.
TRADE_KEYS = PRE_EXISTING_TRADE_KEYS | OPERATIONAL_TRADE_KEYS

# Forma del snapshot top-level que ya consumia `/api/v1/state`.
TOP_LEVEL_KEYS = {
    "active_trades",
    "active_trades_count",
    "available_balance",
    "balance",
    "circuit_breaker_active",
    "consensus",
    "daily_pnl_pct",
    "daily_pnl_usd",
    "guardian_stats",
    "halt_system_active",
    "integrity_lock_active",
    "is_paused",
    "mode",
    "radar",
    "regime",
    "scanner_pairs",
    "sentiment",
    "sentiment_color",
    "shadow_trades",
    "shadow_trades_count",
    "stop_requested",
    "telemetry",
    "ts",
    "uptime_seconds",
    "ws_reconciliation_in_progress",
}


class _FakeBot:
    def __init__(self, active_trades):
        self.lock = threading.Lock()
        self.balance_lock = threading.Lock()
        self.db_lock = threading.Lock()
        self.balance = 100.0
        self.available_balance = 100.0
        self.daily_initial_balance = 100.0
        self.active_trades = active_trades
        self.brain = SimpleNamespace(get_stats=lambda: {})
        self.is_running = False


def _open_trade(symbol="BTC/USDT", **extra):
    trade = {
        "symbol": symbol,
        "side": "BUY",
        "entry_price": 100.0,
        "current_price": 101.0,
        "sl": 95.0,
        "tp": 120.0,
        "size": 25.0,
        "pnl_pct": 1.0,
        "status": "OPEN",
        "open_time": 1_700_000_000.0,
    }
    trade.update(extra)
    return trade


def _write_snapshot(trades, paper_mode):
    """Escribe el snapshot real a un STATE_FILE temporal y lo relee."""
    bot = _FakeBot({trade["symbol"]: trade for trade in trades})
    with tempfile.TemporaryDirectory() as tmpdir:
        path = os.path.join(tmpdir, "state.json")
        with patch.object(state_snapshot, "STATE_FILE", path):
            with patch.object(Config, "PAPER_MODE", paper_mode):
                state_snapshot._write_state_snapshot(bot)
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)


def _only_trade(snapshot):
    trades = snapshot["active_trades"] + snapshot["shadow_trades"]
    assert len(trades) == 1, trades
    return trades[0]


class StateSnapshotShapeTest(unittest.TestCase):
    """PRESERVE: la forma del snapshot no cambia salvo el alta de T2."""

    def test_per_trade_whitelist_is_exactly_previous_fields_plus_operational(self):
        snapshot = _write_snapshot([_open_trade()], paper_mode=False)

        self.assertEqual(set(_only_trade(snapshot)), TRADE_KEYS)

    def test_top_level_shape_is_unchanged(self):
        snapshot = _write_snapshot([_open_trade()], paper_mode=False)

        self.assertEqual(set(snapshot), TOP_LEVEL_KEYS)

    def test_mode_and_shadow_split_stay_unchanged(self):
        real = _open_trade("BTC/USDT")
        shadow = _open_trade("ETH/USDT", is_shadow=True, sl_exchange_order_id=None)

        snapshot = _write_snapshot([real, shadow], paper_mode=False)

        self.assertEqual(snapshot["mode"], "REAL")
        self.assertEqual(snapshot["active_trades_count"], 1)
        self.assertEqual(snapshot["shadow_trades_count"], 1)
        self.assertEqual(snapshot["active_trades"][0]["symbol"], "BTC/USDT")
        self.assertEqual(snapshot["shadow_trades"][0]["symbol"], "ETH/USDT")
        # Los campos previos conservan su valor y su recorte.
        self.assertEqual(snapshot["active_trades"][0]["entry_price"], 100.0)
        self.assertEqual(snapshot["active_trades"][0]["size"], 25.0)
        self.assertEqual(snapshot["active_trades"][0]["pnl_usd"], 0.25)

    def test_paper_mode_still_labels_session_as_paper(self):
        snapshot = _write_snapshot([_open_trade()], paper_mode=True)

        self.assertEqual(snapshot["mode"], "PAPER")


class StateSnapshotRecoveryFieldsTest(unittest.TestCase):
    """S4: recuperacion visible por posicion abierta."""

    def test_trade_without_gap_reports_zero_offset_and_no_gap(self):
        trade = _open_trade(sl_exchange_order_id="8244312")

        projected = _only_trade(_write_snapshot([trade], paper_mode=False))

        self.assertEqual(projected["clock_offset_minutes"], 0.0)
        self.assertEqual(projected["recovery_gap_minutes"], 0.0)
        self.assertIsNone(projected["recovery_gap_at"])

    def test_trade_with_recorded_gap_reports_the_three_fields(self):
        trade = _open_trade(
            clock_offset_minutes=45.0,
            recovery_gap_minutes=15.0,
            recovery_gap_at="2026-11-02T03:04:05+00:00",
        )

        projected = _only_trade(_write_snapshot([trade], paper_mode=False))

        self.assertEqual(projected["clock_offset_minutes"], 45.0)
        self.assertEqual(projected["recovery_gap_minutes"], 15.0)
        self.assertEqual(projected["recovery_gap_at"], "2026-11-02T03:04:05+00:00")

    def test_corrupt_recovery_values_degrade_to_zero_or_absent(self):
        negative = _open_trade(
            "BTC/USDT",
            clock_offset_minutes=-90.0,
            recovery_gap_minutes="not-a-number",
            recovery_gap_at="not-a-timestamp",
        )
        non_finite = _open_trade(
            "ETH/USDT",
            clock_offset_minutes=float("nan"),
            recovery_gap_minutes=float("inf"),
            recovery_gap_at=12345,
        )
        missing = _open_trade("SOL/USDT")

        snapshot = _write_snapshot([negative, non_finite, missing], paper_mode=False)
        by_symbol = {t["symbol"]: t for t in snapshot["active_trades"]}

        self.assertEqual(by_symbol["BTC/USDT"]["clock_offset_minutes"], 0.0)
        self.assertEqual(by_symbol["BTC/USDT"]["recovery_gap_minutes"], 0.0)
        self.assertIsNone(by_symbol["BTC/USDT"]["recovery_gap_at"])
        self.assertEqual(by_symbol["ETH/USDT"]["clock_offset_minutes"], 0.0)
        self.assertEqual(by_symbol["ETH/USDT"]["recovery_gap_minutes"], 0.0)
        self.assertIsNone(by_symbol["ETH/USDT"]["recovery_gap_at"])
        self.assertEqual(by_symbol["SOL/USDT"]["clock_offset_minutes"], 0.0)
        self.assertEqual(by_symbol["SOL/USDT"]["recovery_gap_minutes"], 0.0)
        self.assertIsNone(by_symbol["SOL/USDT"]["recovery_gap_at"])


class StateSnapshotProtectionFieldsTest(unittest.TestCase):
    """S3: distinguir stop en exchange, solo en proceso, o ninguno."""

    def test_real_mode_with_real_exchange_id_reports_exchange(self):
        trade = _open_trade(sl_exchange_order_id="8244312")

        projected = _only_trade(_write_snapshot([trade], paper_mode=False))

        self.assertEqual(projected["sl_exchange_order_id"], "8244312")
        self.assertEqual(projected["sl_protected_by"], "EXCHANGE")

    def test_numeric_exchange_id_is_projected_as_text(self):
        trade = _open_trade(sl_exchange_order_id=8244312)

        projected = _only_trade(_write_snapshot([trade], paper_mode=False))

        self.assertEqual(projected["sl_exchange_order_id"], "8244312")
        self.assertEqual(projected["sl_protected_by"], "EXCHANGE")

    def test_shadow_trade_with_fake_id_reports_process(self):
        trade = _open_trade(
            is_shadow=True, sl_exchange_order_id="shadow-sl-9f1c2b3d4e5f"
        )

        snapshot = _write_snapshot([trade], paper_mode=False)
        projected = snapshot["shadow_trades"][0]

        self.assertEqual(projected["sl_protected_by"], "PROCESS")
        self.assertEqual(projected["sl_exchange_order_id"], "shadow-sl-9f1c2b3d4e5f")

    def test_paper_session_with_exchange_looking_id_reports_process(self):
        trade = _open_trade(sl_exchange_order_id="8244312")

        projected = _only_trade(_write_snapshot([trade], paper_mode=True))

        self.assertEqual(projected["sl_protected_by"], "PROCESS")

    def test_real_mode_without_exchange_id_reports_unverified_not_process(self):
        """REAL con stop local y sin orden en el exchange es un incidente, no una simulacion."""
        trade = _open_trade(sl=95.0, sl_exchange_order_id=None)

        projected = _only_trade(_write_snapshot([trade], paper_mode=False))

        self.assertIsNone(projected["sl_exchange_order_id"])
        self.assertEqual(projected["sl_protected_by"], "UNVERIFIED")
        self.assertNotEqual(projected["sl_protected_by"], "PROCESS")

    def test_real_mode_with_exchange_id_reports_exchange(self):
        trade = _open_trade(sl=95.0, sl_exchange_order_id="8244312")

        projected = _only_trade(_write_snapshot([trade], paper_mode=False))

        self.assertEqual(projected["sl_protected_by"], "EXCHANGE")

    def test_trade_with_no_stop_reports_none(self):
        trade = _open_trade()
        trade.pop("sl")

        projected = _only_trade(_write_snapshot([trade], paper_mode=False))

        self.assertIsNone(projected["sl_exchange_order_id"])
        self.assertEqual(projected["sl_protected_by"], "NONE")

    def test_corrupt_stop_id_neither_leaks_nor_claims_exchange(self):
        trade = _open_trade(sl_exchange_order_id={"id": "8244312"})
        trade.pop("sl")

        projected = _only_trade(_write_snapshot([trade], paper_mode=False))

        self.assertIsNone(projected["sl_exchange_order_id"])
        self.assertEqual(projected["sl_protected_by"], "NONE")


if __name__ == "__main__":
    unittest.main()
