import unittest
from datetime import UTC, datetime, timedelta
from threading import RLock
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, patch

from core.reconciliation import (
    classify_adoption_stops as reconciliation_classify_adoption_stops,
    generate_client_order_id,
    reconcile_bootstrap_state,
    recover_halt_if_exchange_consistent,
)


def _valid_hard_sl_ack(
    symbol: str,
    sl_side: str,
    amount: float,
    order_id: str = "sl-1",
    stop_price: float | None = None,
) -> dict:
    """ACK estructuralmente válido; con stop_price prueba también el trigger."""
    ack = {
        "id": order_id,
        "symbol": symbol,
        "type": "STOP_MARKET",
        "side": sl_side.lower(),
        "amount": amount,
        "status": "open",
        "info": {"reduceOnly": True},
    }
    if stop_price is not None:
        ack["stopPrice"] = stop_price
    return ack


def _echo_hard_sl(*order_ids: str):
    """place_hard_sl mock whose ACK echoes the requested trigger, as Binance does."""
    ids = iter(order_ids)

    def _place(symbol, side, amount, stop_price, **_kwargs):
        sl_side = "sell" if str(side).upper() == "BUY" else "buy"
        return _valid_hard_sl_ack(symbol, sl_side, amount, next(ids), stop_price)

    return MagicMock(side_effect=_place)


class ReconciliationTest(unittest.TestCase):
    @patch("core.reconciliation.Config.PAPER_MODE", True)
    @patch("core.reconciliation.Config.PAPER_INITIAL_BALANCE", 1000.0)
    def test_paper_bootstrap_reconciliation_skips_exchange_and_restores_margin(self):
        execution = SimpleNamespace(
            fetch_positions=MagicMock(), supports_real_positions=False
        )
        bot = SimpleNamespace(
            lock=RLock(),
            balance_lock=RLock(),
            execution=execution,
            balance=1000.0,
            available_balance=1000.0,
            daily_initial_balance=1000.0,
            active_trades={
                "BTC/USDT": {
                    "is_shadow": True,
                    "margin_used": 35.0,
                    "margin_released": False,
                }
            },
            halt_system_active=False,
            integrity_lock_active=True,
        )

        reconcile_bootstrap_state(bot)

        execution.fetch_positions.assert_not_called()
        self.assertEqual(bot.available_balance, 965.0)
        self.assertFalse(bot.integrity_lock_active)

    @patch("core.reconciliation.Config.PAPER_MODE", True)
    def test_paper_bootstrap_halts_on_persisted_real_trade(self):
        execution = SimpleNamespace(
            fetch_positions=MagicMock(), supports_real_positions=False
        )
        brain = SimpleNamespace(save_error_snapshot=MagicMock())
        bot = SimpleNamespace(
            execution=execution,
            active_trades={
                "BTC/USDT": {
                    "symbol": "BTC/USDT",
                    "is_shadow": False,
                    "simulated_real": False,
                }
            },
            db_lock=RLock(),
            brain=brain,
            log=MagicMock(),
            is_paused=False,
            integrity_lock_active=False,
            halt_system_active=False,
        )

        reconcile_bootstrap_state(bot)

        execution.fetch_positions.assert_not_called()
        self.assertTrue(bot.is_paused)
        self.assertTrue(bot.integrity_lock_active)
        self.assertTrue(bot.halt_system_active)
        brain.save_error_snapshot.assert_called_once()

    @patch("core.reconciliation.Config.PAPER_MODE", True)
    @patch("core.reconciliation.Config.PAPER_INITIAL_BALANCE", 1000.0)
    def test_paper_bootstrap_preserves_restored_zero_equity(self):
        bot = SimpleNamespace(
            execution=SimpleNamespace(supports_real_positions=False),
            active_trades={},
            balance=0.0,
            available_balance=0.0,
            daily_initial_balance=1000.0,
            _simulated_wallet_initialized=True,
            halt_system_active=False,
            integrity_lock_active=False,
        )

        reconcile_bootstrap_state(bot)

        self.assertEqual(bot.balance, 0.0)
        self.assertEqual(bot.available_balance, 0.0)

    def test_client_order_id_is_deterministic(self):
        a = generate_client_order_id("BTC/USDT", "BUY", 1712222222.123, "abc123")
        b = generate_client_order_id("BTC/USDT", "BUY", 1712222222.123, "abc123")
        self.assertEqual(a, b)
        # Nuevo formato: E_{hash}
        self.assertTrue(a.startswith("E_"), f"Expected 'E_' prefix, got: {a}")

    def test_integrity_lock_is_enabled_when_balance_diff_is_high(self):
        from config import Config as RealConfig

        original_paper_mode = RealConfig.PAPER_MODE

        try:
            RealConfig.PAPER_MODE = False
            bot = SimpleNamespace()
            bot.lock = RLock()
            bot.db_lock = RLock()
            bot.active_trades = {}
            bot.balance = 100.0
            bot.is_paused = False
            bot.integrity_lock_active = False
            bot.log = MagicMock()
            bot.execution = SimpleNamespace(
                fetch_positions=lambda: [], fetch_open_orders=lambda: []
            )
            bot.get_current_balance = lambda: 80.0
            bot.brain = SimpleNamespace(
                save_active_trade_state=MagicMock(),
                save_error_snapshot=MagicMock(),
                delete_active_trade_state=MagicMock(),
            )

            from core.reconciliation import reconcile_bootstrap_state

            reconcile_bootstrap_state(bot)

            self.assertTrue(
                bot.integrity_lock_active, "integrity_lock_active should be True"
            )
            self.assertTrue(bot.is_paused, "is_paused should be True")
        finally:
            RealConfig.PAPER_MODE = original_paper_mode

    def test_adopts_exchange_orphan_position(self):
        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {}
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=lambda: [
                {
                    "symbol": "ETH/USDT:USDT",
                    "contracts": 0.5,
                    "side": "long",
                    "entryPrice": 3000,
                }
            ],
            fetch_open_orders=lambda: [],
            place_hard_sl=MagicMock(),
        )
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        reconcile_bootstrap_state(bot)

        self.assertIn("ETH/USDT", bot.active_trades)
        trade = bot.active_trades["ETH/USDT"]
        self.assertTrue(trade.get("adopted_orphan", False))
        bot.execution.place_hard_sl.assert_called_once()
        self.assertIn("sl_client_order_id", trade)
        self.assertIn("client_order_id", bot.execution.place_hard_sl.call_args.kwargs)

    @patch("core.reconciliation.Config.MAX_RISK_USD", 2.0)
    @patch("core.reconciliation.Config.RISK_PER_TRADE_PCT", 0.012)
    def test_adopts_exchange_orphan_reusing_existing_stop(self):
        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {}
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=lambda: [
                {
                    "symbol": "ETH/USDT:USDT",
                    "contracts": 0.5,
                    "side": "long",
                    "entryPrice": 3000,
                }
            ],
            fetch_open_orders=lambda: [
                {
                    "id": "existing-sl",
                    "symbol": "ETH/USDT",
                    "type": "STOP_MARKET",
                    "side": "SELL",
                    "reduceOnly": True,
                    "amount": 0.5,
                    # Tighter than the adopted budget stop (3000 - 1.2/0.5 = 2997.6):
                    # valid coverage, so the existing stop is retained, not replaced.
                    "stopPrice": 2998.0,
                    "clientOrderId": "S_EXISTING",
                }
            ],
            place_hard_sl=MagicMock(
                return_value=_valid_hard_sl_ack("ETH/USDT", "sell", 0.5, "duplicate-sl")
            ),
            fetch_ticker=lambda s: {"last": 2950},
        )
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        reconcile_bootstrap_state(bot)

        self.assertIn("ETH/USDT", bot.active_trades)
        trade = bot.active_trades["ETH/USDT"]
        self.assertEqual(trade.get("sl_exchange_order_id"), "existing-sl")
        self.assertEqual(trade.get("sl_client_order_id"), "S_EXISTING")
        bot.execution.place_hard_sl.assert_not_called()

    @patch("core.reconciliation.send_telegram_msg")
    def test_orphan_adoption_persists_open_state_only_after_hard_sl(self, mocked_tg):
        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {}
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=lambda: [
                {
                    "symbol": "ETH/USDT:USDT",
                    "contracts": 0.5,
                    "side": "long",
                    "entryPrice": 3000,
                }
            ],
            fetch_open_orders=lambda: [],
            place_hard_sl=_echo_hard_sl("sl-confirmed"),
            fetch_ticker=lambda s: {"last": 2950},
        )
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        reconcile_bootstrap_state(bot)

        self.assertEqual(bot.brain.save_active_trade_state.call_count, 1)
        saved_symbol, saved_trade = bot.brain.save_active_trade_state.call_args.args
        self.assertEqual(saved_symbol, "ETH/USDT")
        self.assertEqual(saved_trade.get("sl_exchange_order_id"), "sl-confirmed")
        self.assertEqual(saved_trade.get("status"), "OPEN")

    @patch("core.reconciliation.Config.PAPER_MODE", False)
    @patch("core.reconciliation.OperationalConfig.ORPHAN_ADOPTION_MIN_SIZE_USD", 10.0)
    def test_real_unadoptable_orphan_halts_instead_of_ignoring(self):
        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {}
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.halt_system_active = False
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=lambda: [
                {
                    "symbol": "DOGE/USDT:USDT",
                    "contracts": 1.0,
                    "side": "long",
                    "entryPrice": 1.0,
                }
            ],
            fetch_open_orders=lambda: [],
            place_hard_sl=MagicMock(),
        )
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        reconcile_bootstrap_state(bot)

        self.assertTrue(bot.is_paused)
        self.assertTrue(bot.integrity_lock_active)
        self.assertTrue(bot.halt_system_active)
        self.assertNotIn("DOGE/USDT", bot.active_trades)
        bot.execution.place_hard_sl.assert_not_called()
        bot.brain.save_error_snapshot.assert_any_call(
            "DOGE/USDT",
            "REAL_ORPHAN_UNADOPTABLE_HALT",
            ANY,
        )

    @patch("core.reconciliation.Config.PAPER_MODE", False)
    def test_real_bootstrap_halts_when_open_orders_lookup_fails(self):
        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {}
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=lambda: [],
            fetch_open_orders=MagicMock(side_effect=RuntimeError("exchange down")),
        )
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        reconcile_bootstrap_state(bot)

        self.assertTrue(bot.is_paused)
        self.assertTrue(bot.integrity_lock_active)
        self.assertTrue(getattr(bot, "halt_system_active", False))
        bot.brain.save_error_snapshot.assert_called()

    def test_keeps_pending_trade_if_open_order_exists_by_client_order_id(self):
        # Generar ID con nuevo formato
        entry_coid = generate_client_order_id(
            "BTC/USDT", "BUY", 1712222222.123, "abc123"
        )

        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {
            "BTC/USDT": {
                "symbol": "BTC/USDT",
                "side": "BUY",
                "is_shadow": False,
                "status": "PENDING_SEND",
                "entry_client_order_id": entry_coid,
            }
        }
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=lambda: [],
            fetch_open_orders=lambda: [
                {
                    "id": "12345",
                    "symbol": "BTC/USDT",
                    "status": "open",
                    "clientOrderId": entry_coid,
                }
            ],
            fetch_order_by_client_id=lambda _symbol, _coid: None,
            place_hard_sl=MagicMock(),
        )
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        reconcile_bootstrap_state(bot)

        self.assertIn("BTC/USDT", bot.active_trades)
        state = bot.active_trades["BTC/USDT"]
        self.assertEqual(state.get("status"), "PENDING_EXCHANGE_OPEN")
        self.assertEqual(state.get("exchange_open_order_id"), "12345")
        bot.brain.save_error_snapshot.assert_not_called()
        bot.brain.delete_active_trade_state.assert_not_called()

    @patch("core.reconciliation.send_telegram_msg")
    def test_marks_lost_when_no_position_and_no_open_order(self, mocked_tg):
        stale_ts = (datetime.now(UTC) - timedelta(seconds=180)).isoformat()
        # Generar ID con nuevo formato
        missing_coid = generate_client_order_id(
            "BTC/USDT", "BUY", 1712222222.123, "missing"
        )

        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {
            "BTC/USDT": {
                "symbol": "BTC/USDT",
                "side": "BUY",
                "is_shadow": False,
                "status": "PENDING_SEND",
                "entry_client_order_id": missing_coid,
                "intent_created_at_utc": stale_ts,
            }
        }
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=lambda: [],
            fetch_open_orders=lambda: [],
            fetch_order_by_client_id=lambda _symbol, _coid: None,
            place_hard_sl=MagicMock(),
        )
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        reconcile_bootstrap_state(bot)

        self.assertNotIn("BTC/USDT", bot.active_trades)
        bot.brain.save_error_snapshot.assert_called_once()
        bot.brain.delete_active_trade_state.assert_called_once_with("BTC/USDT")
        self.assertEqual(
            bot.brain.save_error_snapshot.call_args[0][1], "INTENT_EXPIRED"
        )
        mocked_tg.assert_called_once()

    def test_keeps_recent_pending_send_when_exchange_still_has_no_order(self):
        fresh_ts = (datetime.now(UTC) - timedelta(seconds=10)).isoformat()
        # Generar ID con nuevo formato
        fresh_coid = generate_client_order_id(
            "BTC/USDT", "BUY", 1712222222.123, "fresh"
        )

        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {
            "BTC/USDT": {
                "symbol": "BTC/USDT",
                "side": "BUY",
                "is_shadow": False,
                "status": "PENDING_SEND",
                "entry_client_order_id": fresh_coid,
                "intent_created_at_utc": fresh_ts,
            }
        }
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.pending_send_stale_seconds = 90
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=lambda: [],
            fetch_open_orders=lambda: [],
            fetch_order_by_client_id=lambda _symbol, _coid: None,
            place_hard_sl=MagicMock(),
        )
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        reconcile_bootstrap_state(bot)

        self.assertIn("BTC/USDT", bot.active_trades)
        self.assertEqual(bot.active_trades["BTC/USDT"].get("status"), "PENDING_SEND")
        bot.brain.delete_active_trade_state.assert_not_called()
        bot.brain.save_error_snapshot.assert_not_called()

    def test_keeps_stale_pending_when_order_lookup_fails_transiently(self):
        stale_ts = (datetime.now(UTC) - timedelta(seconds=180)).isoformat()
        entry_coid = generate_client_order_id(
            "BTC/USDT", "BUY", 1712222222.123, "lookup"
        )

        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {
            "BTC/USDT": {
                "symbol": "BTC/USDT",
                "side": "BUY",
                "is_shadow": False,
                "status": "ENTRY_ACK_UNKNOWN",
                "entry_client_order_id": entry_coid,
                "intent_created_at_utc": stale_ts,
            }
        }
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=lambda: [],
            fetch_open_orders=lambda: [],
            fetch_order_by_client_id=MagicMock(side_effect=RuntimeError("lookup down")),
            place_hard_sl=MagicMock(),
        )
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        reconcile_bootstrap_state(bot)

        self.assertIn("BTC/USDT", bot.active_trades)
        self.assertEqual(
            bot.active_trades["BTC/USDT"].get("status"), "ORDER_LOOKUP_FAILED"
        )
        bot.brain.delete_active_trade_state.assert_not_called()
        bot.brain.save_error_snapshot.assert_any_call(
            "BTC/USDT",
            "ORDER_LOOKUP_FAILED",
            {
                "entry_client_order_id": entry_coid,
                "error": "lookup down",
                "reconciliation_ts": bot.active_trades["BTC/USDT"].get("reconciled_at"),
            },
        )

    def test_recovers_pending_trade_using_explicit_order_lookup(self):
        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {
            "BTC/USDT": {
                "symbol": "BTC/USDT",
                "side": "BUY",
                "is_shadow": False,
                "status": "PENDING_SEND",
                "entry_client_order_id": "sai-v118-explicit",
            }
        }
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=lambda: [],
            fetch_open_orders=lambda: [],
            fetch_order_by_client_id=lambda _symbol, _coid: {
                "id": "777",
                "symbol": "BTC/USDT",
                "status": "new",
                "clientOrderId": "sai-v118-explicit",
            },
            place_hard_sl=MagicMock(),
        )
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        reconcile_bootstrap_state(bot)

        self.assertIn("BTC/USDT", bot.active_trades)
        state = bot.active_trades["BTC/USDT"]
        self.assertEqual(state.get("status"), "PENDING_EXCHANGE_OPEN")
        self.assertEqual(state.get("exchange_open_order_id"), "777")
        bot.brain.delete_active_trade_state.assert_not_called()

    def test_marks_open_trade_lost_when_only_residual_order_exists(self):
        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {
            "XRP/USDT": {
                "symbol": "XRP/USDT",
                "side": "BUY",
                "is_shadow": False,
                "status": "OPEN",
                "entry_client_order_id": "entry-xrp",
            }
        }
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=lambda: [],
            fetch_open_orders=lambda: [
                {
                    "id": "sl-xyz",
                    "symbol": "XRP/USDT",
                    "status": "open",
                    "clientOrderId": "sl-xrp",
                }
            ],
            fetch_order_by_client_id=lambda _symbol, _coid: None,
            place_hard_sl=MagicMock(),
        )
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        reconcile_bootstrap_state(bot)

        self.assertNotIn("XRP/USDT", bot.active_trades)
        bot.brain.save_error_snapshot.assert_called_once()
        self.assertEqual(
            bot.brain.save_error_snapshot.call_args[0][1], "LOST_IN_TRANSMISSION"
        )
        bot.brain.delete_active_trade_state.assert_called_once_with("XRP/USDT")

    @patch("core.reconciliation.Config.PAPER_MODE", True)
    def test_reconciliation_aborts_without_mutating_state_when_positions_fail(self):
        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {
            "BTC/USDT": {"symbol": "BTC/USDT", "status": "OPEN", "is_shadow": False}
        }
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=MagicMock(side_effect=RuntimeError("down"))
        )
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        reconcile_bootstrap_state(bot)

        self.assertIn("BTC/USDT", bot.active_trades)
        bot.brain.save_active_trade_state.assert_not_called()
        bot.brain.save_error_snapshot.assert_not_called()
        bot.brain.delete_active_trade_state.assert_not_called()

    @patch("core.reconciliation.Config.PAPER_MODE", False)
    def test_reconciliation_halts_real_mode_when_positions_fail(self):
        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {
            "BTC/USDT": {"symbol": "BTC/USDT", "status": "OPEN", "is_shadow": False}
        }
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.halt_system_active = False
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=MagicMock(side_effect=RuntimeError("down"))
        )
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        reconcile_bootstrap_state(bot)

        self.assertTrue(bot.is_paused)
        self.assertTrue(bot.integrity_lock_active)
        self.assertTrue(bot.halt_system_active)
        bot.brain.save_error_snapshot.assert_called_once()
        bot.brain.delete_active_trade_state.assert_not_called()

    def test_reconciliation_skips_integrity_lock_when_balance_fetch_fails(self):
        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {}
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=lambda: [], fetch_open_orders=lambda: []
        )
        bot.get_current_balance = MagicMock(side_effect=RuntimeError("balance down"))
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        reconcile_bootstrap_state(bot)

        self.assertFalse(bot.integrity_lock_active)
        self.assertFalse(bot.is_paused)


class OrphanAdoptionTest(unittest.TestCase):
    @patch("core.reconciliation.send_telegram_msg")
    def test_orphan_rejected_below_min_size(self, mocked_tg):
        from core.config.operational import OperationalConfig

        original_min = getattr(OperationalConfig, "ORPHAN_ADOPTION_MIN_SIZE_USD", 10.0)
        original_max = getattr(
            OperationalConfig, "ORPHAN_ADOPTION_MAX_SIZE_USD", 10000.0
        )
        OperationalConfig.ORPHAN_ADOPTION_MIN_SIZE_USD = 10.0
        OperationalConfig.ORPHAN_ADOPTION_MAX_SIZE_USD = 10000.0

        try:
            bot = SimpleNamespace()
            bot.lock = RLock()
            bot.db_lock = RLock()
            bot.active_trades = {}
            bot.balance = 100.0
            bot.is_paused = False
            bot.integrity_lock_active = False
            bot.log = MagicMock()
            bot.execution = SimpleNamespace(
                fetch_positions=lambda: [
                    {
                        "symbol": "ETH/USDT:USDT",
                        "contracts": 0.001,
                        "side": "long",
                        "entryPrice": 3000,
                    }
                ],
                fetch_open_orders=lambda: [],
                place_hard_sl=MagicMock(),
                fetch_ticker=lambda s: {"last": 3000},
            )
            bot.get_current_balance = lambda: 100.0
            bot.brain = SimpleNamespace(
                save_active_trade_state=MagicMock(),
                save_error_snapshot=MagicMock(),
                delete_active_trade_state=MagicMock(),
            )

            reconcile_bootstrap_state(bot)

            self.assertNotIn("ETH/USDT", bot.active_trades)
        finally:
            OperationalConfig.ORPHAN_ADOPTION_MIN_SIZE_USD = original_min
            OperationalConfig.ORPHAN_ADOPTION_MAX_SIZE_USD = original_max

    @patch("core.reconciliation.send_telegram_msg")
    def test_orphan_rejected_above_max_size(self, mocked_tg):
        from core.config.operational import OperationalConfig

        original_min = getattr(OperationalConfig, "ORPHAN_ADOPTION_MIN_SIZE_USD", 10.0)
        original_max = getattr(
            OperationalConfig, "ORPHAN_ADOPTION_MAX_SIZE_USD", 10000.0
        )
        OperationalConfig.ORPHAN_ADOPTION_MIN_SIZE_USD = 10.0
        OperationalConfig.ORPHAN_ADOPTION_MAX_SIZE_USD = 10000.0

        try:
            bot = SimpleNamespace()
            bot.lock = RLock()
            bot.db_lock = RLock()
            bot.active_trades = {}
            bot.balance = 100.0
            bot.is_paused = False
            bot.integrity_lock_active = False
            bot.log = MagicMock()
            bot.execution = SimpleNamespace(
                fetch_positions=lambda: [
                    {
                        "symbol": "ETH/USDT:USDT",
                        "contracts": 10.0,
                        "side": "long",
                        "entryPrice": 3000,
                    }
                ],
                fetch_open_orders=lambda: [],
                place_hard_sl=MagicMock(),
                fetch_ticker=lambda s: {"last": 3000},
            )
            bot.get_current_balance = lambda: 100.0
            bot.brain = SimpleNamespace(
                save_active_trade_state=MagicMock(),
                save_error_snapshot=MagicMock(),
                delete_active_trade_state=MagicMock(),
            )

            reconcile_bootstrap_state(bot)

            self.assertNotIn("ETH/USDT", bot.active_trades)
        finally:
            OperationalConfig.ORPHAN_ADOPTION_MIN_SIZE_USD = original_min
            OperationalConfig.ORPHAN_ADOPTION_MAX_SIZE_USD = original_max

    @patch("core.reconciliation.send_telegram_msg")
    @patch("core.reconciliation.Config.MAX_RISK_USD", 2.0)
    @patch("core.reconciliation.Config.RISK_PER_TRADE_PCT", 0.012)
    def test_orphan_adopted_with_dynamic_sl(self, mocked_tg):
        from config import Config
        from core.config.operational import OperationalConfig

        original_min = getattr(OperationalConfig, "ORPHAN_ADOPTION_MIN_SIZE_USD", 10.0)
        original_max = getattr(
            OperationalConfig, "ORPHAN_ADOPTION_MAX_SIZE_USD", 10000.0
        )
        OperationalConfig.ORPHAN_ADOPTION_MIN_SIZE_USD = 10.0
        OperationalConfig.ORPHAN_ADOPTION_MAX_SIZE_USD = 10000.0

        try:
            bot = SimpleNamespace()
            bot.lock = RLock()
            bot.db_lock = RLock()
            bot.active_trades = {}
            bot.balance = 100.0
            bot.is_paused = False
            bot.integrity_lock_active = False
            bot.log = MagicMock()
            bot.execution = SimpleNamespace(
                fetch_positions=lambda: [
                    {
                        "symbol": "ETH/USDT:USDT",
                        "contracts": 0.5,
                        "side": "long",
                        "entryPrice": 3000,
                    }
                ],
                fetch_open_orders=lambda: [],
                place_hard_sl=MagicMock(
                    return_value=_valid_hard_sl_ack("ETH/USDT", "sell", 0.5, "sl-123")
                ),
                fetch_ticker=lambda s: {"last": 2950},
            )
            bot.get_current_balance = lambda: 100.0
            bot.brain = SimpleNamespace(
                save_active_trade_state=MagicMock(),
                save_error_snapshot=MagicMock(),
                delete_active_trade_state=MagicMock(),
            )

            reconcile_bootstrap_state(bot)

            self.assertIn("ETH/USDT", bot.active_trades)
            trade = bot.active_trades["ETH/USDT"]
            self.assertTrue(trade.get("adopted_orphan"))
            # S2: the adopted stop is derived from the combined risk budget
            # min(balance * RISK_PER_TRADE_PCT, MAX_RISK_USD), capped by the ATR
            # candidate when that one is tighter; it is not a literal +/-5%.
            derived_sl = (
                3000
                - min(bot.balance * Config.RISK_PER_TRADE_PCT, Config.MAX_RISK_USD)
                / 0.5
            )
            self.assertAlmostEqual(trade["sl"], derived_sl, places=2)
            self.assertAlmostEqual(trade["sl"], 2997.6, places=2)
        finally:
            OperationalConfig.ORPHAN_ADOPTION_MIN_SIZE_USD = original_min
            OperationalConfig.ORPHAN_ADOPTION_MAX_SIZE_USD = original_max

    @patch("core.reconciliation.send_telegram_msg")
    def test_orphan_without_hard_sl_halts_runtime(self, mocked_tg):
        from core.config.operational import OperationalConfig

        original_min = getattr(OperationalConfig, "ORPHAN_ADOPTION_MIN_SIZE_USD", 10.0)
        original_max = getattr(
            OperationalConfig, "ORPHAN_ADOPTION_MAX_SIZE_USD", 10000.0
        )
        OperationalConfig.ORPHAN_ADOPTION_MIN_SIZE_USD = 10.0
        OperationalConfig.ORPHAN_ADOPTION_MAX_SIZE_USD = 10000.0

        try:
            bot = SimpleNamespace()
            bot.lock = RLock()
            bot.db_lock = RLock()
            bot.active_trades = {}
            bot.balance = 100.0
            bot.is_paused = False
            bot.integrity_lock_active = False
            bot.halt_system_active = False
            bot.log = MagicMock()
            bot.execution = SimpleNamespace(
                fetch_positions=lambda: [
                    {
                        "symbol": "ETH/USDT:USDT",
                        "contracts": 0.5,
                        "side": "long",
                        "entryPrice": 3000,
                    }
                ],
                fetch_open_orders=lambda: [],
                place_hard_sl=MagicMock(return_value=None),
                fetch_ticker=lambda s: {"last": 2950},
            )
            bot.get_current_balance = lambda: 100.0
            bot.brain = SimpleNamespace(
                save_active_trade_state=MagicMock(),
                save_error_snapshot=MagicMock(),
                delete_active_trade_state=MagicMock(),
            )

            reconcile_bootstrap_state(bot)

            self.assertIn("ETH/USDT", bot.active_trades)
            self.assertEqual(
                bot.active_trades["ETH/USDT"].get("status"), "ADOPTED_UNPROTECTED"
            )
            self.assertTrue(bot.is_paused)
            self.assertTrue(bot.integrity_lock_active)
            self.assertTrue(bot.halt_system_active)
            bot.brain.save_error_snapshot.assert_called()
        finally:
            OperationalConfig.ORPHAN_ADOPTION_MIN_SIZE_USD = original_min
            OperationalConfig.ORPHAN_ADOPTION_MAX_SIZE_USD = original_max

    @patch("core.reconciliation.send_telegram_msg")
    @patch("core.reconciliation.Config.MAX_RISK_USD", 2.0)
    @patch("core.reconciliation.Config.RISK_PER_TRADE_PCT", 0.012)
    def test_orphan_fallback_to_fixed_percentage_when_ticker_fails(self, mocked_tg):
        from config import Config
        from core.config.operational import OperationalConfig

        original_min = getattr(OperationalConfig, "ORPHAN_ADOPTION_MIN_SIZE_USD", 10.0)
        original_max = getattr(
            OperationalConfig, "ORPHAN_ADOPTION_MAX_SIZE_USD", 10000.0
        )
        OperationalConfig.ORPHAN_ADOPTION_MIN_SIZE_USD = 10.0
        OperationalConfig.ORPHAN_ADOPTION_MAX_SIZE_USD = 10000.0

        try:
            bot = SimpleNamespace()
            bot.lock = RLock()
            bot.db_lock = RLock()
            bot.active_trades = {}
            bot.balance = 100.0
            bot.is_paused = False
            bot.integrity_lock_active = False
            bot.log = MagicMock()
            bot.execution = SimpleNamespace(
                fetch_positions=lambda: [
                    {
                        "symbol": "ETH/USDT:USDT",
                        "contracts": 0.5,
                        "side": "long",
                        "entryPrice": 3000,
                    }
                ],
                fetch_open_orders=lambda: [],
                place_hard_sl=MagicMock(
                    return_value=_valid_hard_sl_ack("ETH/USDT", "sell", 0.5, "sl-123")
                ),
                fetch_ticker=MagicMock(side_effect=RuntimeError("API error")),
            )
            bot.get_current_balance = lambda: 100.0
            bot.brain = SimpleNamespace(
                save_active_trade_state=MagicMock(),
                save_error_snapshot=MagicMock(),
                delete_active_trade_state=MagicMock(),
            )

            reconcile_bootstrap_state(bot)

            self.assertIn("ETH/USDT", bot.active_trades)
            trade = bot.active_trades["ETH/USDT"]
            # The pre-S2 percentage fallback still runs without a ticker, but the
            # adopted stop now derives from the combined risk budget (S2).
            expected_sl = (
                3000
                - min(bot.balance * Config.RISK_PER_TRADE_PCT, Config.MAX_RISK_USD)
                / 0.5
            )
            self.assertAlmostEqual(trade["sl"], expected_sl, places=2)
            self.assertAlmostEqual(trade["sl"], 2997.6, places=2)
        finally:
            OperationalConfig.ORPHAN_ADOPTION_MIN_SIZE_USD = original_min
            OperationalConfig.ORPHAN_ADOPTION_MAX_SIZE_USD = original_max


class ChildOrderIdTest(unittest.TestCase):
    def test_child_id_is_deterministic(self):
        from core.reconciliation import generate_child_client_order_id

        a = generate_child_client_order_id("E_abc123def456abc123de", "SL")
        b = generate_child_client_order_id("E_abc123def456abc123de", "SL")
        self.assertEqual(a, b)

    def test_child_id_is_short(self):
        from core.reconciliation import generate_child_client_order_id

        for leg in ("SL", "TP", "UNKNOWN_LEG"):
            cid = generate_child_client_order_id("E_abc123def456abc123de", leg)
            self.assertLessEqual(
                len(cid),
                32,
                f"Child ID for leg {leg} exceeds 32 chars: {cid} (len={len(cid)})",
            )

    def test_child_id_does_not_exceed_binance_limit(self):
        from core.reconciliation import generate_child_client_order_id

        cid = generate_child_client_order_id("E_" + "x" * 28, "SL")
        self.assertLessEqual(
            len(cid),
            36,
            f"Child ID exceeds Binance 36 chars limit: {cid} (len={len(cid)})",
        )

    def test_child_id_uses_leg_prefix(self):
        from core.reconciliation import generate_child_client_order_id

        cid_sl = generate_child_client_order_id("E_abc", "SL")
        cid_tp = generate_child_client_order_id("E_abc", "TP")
        self.assertNotEqual(cid_sl, cid_tp)
        self.assertTrue(any(part.startswith("SL") for part in cid_sl.split("_")))
        self.assertTrue(any(part.startswith("TP") for part in cid_tp.split("_")))


class RealBootstrapReconciliationFailureTest(unittest.TestCase):
    def _bot(self, execution):
        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {}
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.halt_system_active = False
        bot.log = MagicMock()
        bot.execution = execution
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )
        return bot

    @patch("core.reconciliation.Config.PAPER_MODE", False)
    def test_real_fetch_positions_failure_halts_bootstrap_reconciliation(self):
        execution = SimpleNamespace(
            fetch_positions=MagicMock(side_effect=RuntimeError("positions down")),
            fetch_open_orders=MagicMock(return_value=[]),
        )
        bot = self._bot(execution)

        reconcile_bootstrap_state(bot)

        self.assertTrue(bot.is_paused)
        self.assertTrue(bot.integrity_lock_active)
        self.assertTrue(bot.halt_system_active)
        bot.brain.save_error_snapshot.assert_called_with(
            "SYSTEM",
            "BOOTSTRAP_RECONCILIATION_FAILED",
            {"error": "positions down", "source": "fetch_positions"},
        )
        execution.fetch_open_orders.assert_not_called()

    @patch("core.reconciliation.Config.PAPER_MODE", False)
    def test_real_fetch_open_orders_failure_halts_bootstrap_reconciliation(self):
        execution = SimpleNamespace(
            fetch_positions=MagicMock(return_value=[]),
            fetch_open_orders=MagicMock(side_effect=RuntimeError("orders down")),
        )
        bot = self._bot(execution)

        reconcile_bootstrap_state(bot)

        self.assertTrue(bot.is_paused)
        self.assertTrue(bot.integrity_lock_active)
        self.assertTrue(bot.halt_system_active)
        bot.brain.save_error_snapshot.assert_called_with(
            "SYSTEM",
            "BOOTSTRAP_RECONCILIATION_FAILED",
            {"error": "orders down", "source": "fetch_open_orders"},
        )

    @patch("core.reconciliation.send_telegram_msg")
    @patch("core.reconciliation.Config.PAPER_MODE", False)
    def test_real_dual_hedge_position_same_symbol_adopts_both_legs(self, mocked_tg):
        execution = SimpleNamespace(
            fetch_positions=MagicMock(
                return_value=[
                    {
                        "symbol": "BTC/USDT:USDT",
                        "contracts": 0.1,
                        "side": "long",
                        "entryPrice": 50000,
                    },
                    {
                        "symbol": "BTC/USDT:USDT",
                        "contracts": 0.1,
                        "side": "short",
                        "entryPrice": 50100,
                    },
                ]
            ),
            fetch_open_orders=MagicMock(return_value=[]),
            fetch_ticker=MagicMock(return_value={"last": 50050}),
            place_hard_sl=_echo_hard_sl("sl-buy", "sl-sell"),
        )
        bot = self._bot(execution)

        reconcile_bootstrap_state(bot)

        self.assertFalse(bot.is_paused)
        self.assertFalse(bot.integrity_lock_active)
        self.assertFalse(bot.halt_system_active)
        self.assertEqual(set(bot.active_trades), {"BTC/USDT|BUY", "BTC/USDT|SELL"})
        self.assertEqual(
            bot.active_trades["BTC/USDT|BUY"]["sl_exchange_order_id"], "sl-buy"
        )
        self.assertEqual(
            bot.active_trades["BTC/USDT|SELL"]["sl_exchange_order_id"], "sl-sell"
        )
        self.assertEqual(bot.brain.save_active_trade_state.call_count, 2)
        bot.brain.delete_active_trade_state.assert_not_called()
        self.assertEqual(mocked_tg.call_count, 2)


class BootstrapTriggerCoverageTest(unittest.TestCase):
    _bot = RealBootstrapReconciliationFailureTest._bot

    @patch("core.reconciliation.send_telegram_msg")
    @patch("core.reconciliation.Config.PAPER_MODE", False)
    @patch("core.reconciliation.OperationalConfig.ORPHAN_SL_ATR_MULTIPLIER", 2.0)
    def test_bootstrap_discovery_and_new_ack_require_adequate_trigger(self, telegram):
        # The existing bootstrap target is 98 for BUY, 102 for SELL (entry/market 100).
        # "weaker": a verified full-size stop that misses the target. The invalid
        # replacement ACK is never credited, but that stop stays as the
        # protection (S3) with its own id and trigger; an unreadable trigger is
        # not verified and keeps the unprotected fail-safe.
        for side, trigger, adequate in (
            ("BUY", None, False),
            ("BUY", 90, "weaker"),
            ("BUY", 105, True),
            ("SELL", 110, "weaker"),
            ("SELL", 95, True),
        ):
            with self.subTest(side=side, trigger=trigger):
                stop = _valid_hard_sl_ack(
                    "ETH/USDT",
                    "sell" if side == "BUY" else "buy",
                    0.5,
                    "existing-sl",
                )
                if trigger is not None:
                    stop["stopPrice"] = trigger
                execution = SimpleNamespace(
                    fetch_positions=MagicMock(
                        return_value=[
                            {
                                "symbol": "ETH/USDT",
                                "contracts": 0.5,
                                "side": "long" if side == "BUY" else "short",
                                "entryPrice": 100,
                            }
                        ]
                    ),
                    fetch_open_orders=MagicMock(return_value=[stop]),
                    fetch_ticker=MagicMock(return_value={"last": 100}),
                    place_hard_sl=MagicMock(return_value=dict(stop, id="replacement")),
                )
                bot = self._bot(execution)
                reconcile_bootstrap_state(bot)
                trade = bot.active_trades["ETH/USDT"]
                if adequate is True:
                    execution.place_hard_sl.assert_not_called()
                    self.assertEqual(trade["sl_exchange_order_id"], "existing-sl")
                    self.assertEqual(trade["status"], "OPEN")
                    self.assertFalse(bot.halt_system_active)
                elif adequate == "weaker":
                    execution.place_hard_sl.assert_called_once()
                    self.assertEqual(trade["sl_exchange_order_id"], "existing-sl")
                    self.assertEqual(trade["sl"], trigger)
                    self.assertEqual(trade["status"], "OPEN")
                    self.assertTrue(bot.halt_system_active)
                else:
                    execution.place_hard_sl.assert_called_once()
                    self.assertEqual(trade["status"], "ADOPTED_UNPROTECTED")
                    self.assertNotIn("sl_exchange_order_id", trade)
                    self.assertTrue(bot.halt_system_active)
                self.assertEqual(bot.brain.save_active_trade_state.call_count, 1)


class HaltRecoveryTest(unittest.TestCase):
    _DEFAULT_POSITIONS = object()

    def _bot(self, active_trades=None, positions=_DEFAULT_POSITIONS, balance=100.0):
        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = active_trades or {}
        bot.is_paused = True
        bot.integrity_lock_active = True
        bot.halt_system_active = True
        bot.balance = 0.0
        bot.daily_initial_balance = 0.0
        if positions is self._DEFAULT_POSITIONS:
            positions = []
        bot.execution = SimpleNamespace(
            fetch_positions=MagicMock(return_value=positions),
            fetch_open_orders=MagicMock(return_value=[]),
        )
        bot.get_current_balance = MagicMock(return_value=balance)
        bot.log = MagicMock()
        bot.brain = SimpleNamespace(save_error_snapshot=MagicMock())
        return bot

    def test_recover_halt_requires_consecutive_flat_snapshots(self):
        bot = self._bot()

        ok1, msg1 = recover_halt_if_exchange_consistent(bot, required_snapshots=2)
        ok2, msg2 = recover_halt_if_exchange_consistent(bot, required_snapshots=2)

        self.assertFalse(ok1)
        self.assertIn("1/2", msg1)
        self.assertTrue(ok2)
        self.assertIn("RECOVERY_OK", msg2)
        self.assertFalse(bot.is_paused)
        self.assertFalse(bot.integrity_lock_active)
        self.assertFalse(bot.halt_system_active)
        self.assertEqual(bot.balance, 100.0)

    @patch("core.reconciliation.Config.HALT_RECOVERY_MAX_ATTEMPTS", 2)
    def test_recover_halt_blocks_after_max_attempts(self):
        bot = self._bot()

        ok1, _ = recover_halt_if_exchange_consistent(bot, required_snapshots=3)
        ok2, _ = recover_halt_if_exchange_consistent(bot, required_snapshots=3)
        ok3, msg3 = recover_halt_if_exchange_consistent(bot, required_snapshots=3)

        self.assertFalse(ok1)
        self.assertFalse(ok2)
        self.assertFalse(ok3)
        self.assertIn("MAX_ATTEMPTS", msg3)
        self.assertTrue(bot.halt_system_active)

    def test_recover_halt_resets_count_on_intervening_exposure(self):
        bot = self._bot()

        ok1, msg1 = recover_halt_if_exchange_consistent(bot, required_snapshots=2)
        self.assertFalse(ok1)
        self.assertIn("1/2", msg1)

        # Intervening exposure: must reset the streak.
        bot2 = self._bot(
            positions=[{"symbol": "ETH/USDT:USDT", "contracts": 0.5, "side": "long"}]
        )
        bot2._halt_recovery_state = bot._halt_recovery_state
        bot2.active_trades = bot.active_trades
        bot2.balance = bot.balance
        bot2.daily_initial_balance = bot.daily_initial_balance
        bot2.is_paused = bot.is_paused
        bot2.integrity_lock_active = bot.integrity_lock_active
        bot2.halt_system_active = bot.halt_system_active
        bot2.lock = bot.lock
        bot2.db_lock = bot.db_lock
        bot2.brain = bot.brain
        bot2.log = bot.log
        bot2.get_current_balance = bot.get_current_balance
        ok_blocked, msg_blocked = recover_halt_if_exchange_consistent(
            bot2, required_snapshots=2
        )
        self.assertFalse(ok_blocked)
        self.assertIn("EXCHANGE_EXPOSURE", msg_blocked)

        # Back to flat: count must restart at 1, not continue to 2.
        bot3 = self._bot()  # flat positions by default
        bot3._halt_recovery_state = bot2._halt_recovery_state
        bot3.active_trades = {}
        bot3.balance = 100.0
        bot3.daily_initial_balance = 100.0
        bot3.is_paused = True
        bot3.integrity_lock_active = True
        bot3.halt_system_active = True
        bot3.lock = bot.lock
        bot3.db_lock = bot.db_lock
        bot3.brain = bot.brain
        bot3.log = bot.log
        bot3.get_current_balance = lambda: 100.0
        ok3, msg3 = recover_halt_if_exchange_consistent(bot3, required_snapshots=2)
        self.assertFalse(ok3)
        self.assertIn("1/2", msg3)

    def test_recover_halt_blocks_when_local_real_trade_exists(self):
        bot = self._bot(
            active_trades={"BTC/USDT": {"symbol": "BTC/USDT", "is_shadow": False}}
        )

        ok, msg = recover_halt_if_exchange_consistent(bot, required_snapshots=1)

        self.assertFalse(ok)
        self.assertIn("LOCAL_REAL", msg)
        self.assertTrue(bot.halt_system_active)

    def test_recover_halt_blocks_when_exchange_position_exists(self):
        bot = self._bot(
            positions=[{"symbol": "ETH/USDT:USDT", "contracts": 0.5, "side": "long"}]
        )

        ok, msg = recover_halt_if_exchange_consistent(bot, required_snapshots=1)

        self.assertFalse(ok)
        self.assertIn("EXCHANGE_EXPOSURE", msg)
        self.assertTrue(bot.integrity_lock_active)

    def test_recover_halt_blocks_when_positions_snapshot_is_none(self):
        bot = self._bot(positions=None)

        ok, msg = recover_halt_if_exchange_consistent(bot, required_snapshots=1)

        self.assertFalse(ok)
        self.assertIn("POSITIONS_INVALID", msg)
        self.assertTrue(bot.halt_system_active)

    def test_recover_halt_blocks_when_position_amount_is_missing(self):
        bot = self._bot(positions=[{"symbol": "BTC/USDT:USDT", "info": {}}])

        ok, msg = recover_halt_if_exchange_consistent(bot, required_snapshots=1)

        self.assertFalse(ok)
        self.assertIn("POSITION_AMOUNT_INVALID", msg)
        self.assertTrue(bot.halt_system_active)

    def test_recover_halt_blocks_unknown_symbol_exposure(self):
        bot = self._bot(positions=[{"symbol": "", "contracts": 0.5}])

        ok, msg = recover_halt_if_exchange_consistent(bot, required_snapshots=1)

        self.assertFalse(ok)
        self.assertIn("POSITION_SYMBOL_INVALID", msg)
        self.assertTrue(bot.halt_system_active)

    def test_recover_halt_blocks_contradictory_position_amounts(self):
        bot = self._bot(
            positions=[
                {
                    "symbol": "BTC/USDT:USDT",
                    "contracts": 0.0,
                    "info": {"positionAmt": "0.5"},
                }
            ]
        )

        ok, msg = recover_halt_if_exchange_consistent(bot, required_snapshots=1)

        self.assertFalse(ok)
        self.assertIn("POSITION_AMOUNT_CONTRADICTORY", msg)
        self.assertTrue(bot.halt_system_active)

    def test_recover_halt_blocks_non_finite_balance(self):
        bot = self._bot(balance=float("nan"))

        ok, msg = recover_halt_if_exchange_consistent(bot, required_snapshots=1)

        self.assertFalse(ok)
        self.assertIn("BALANCE_NON_POSITIVE", msg)
        self.assertTrue(bot.halt_system_active)


class BootstrapAdoptionConflictTest(unittest.TestCase):
    """T6/R1-bootstrap-conflict-skip + R2-002.

    An occupied ``trade_key`` used to be logged and counted as adopted while no
    record and no visible trace were produced. It must skip only that record
    and leave a visible, non-halting trace: the existing record already tracks
    that exposure, so nothing is silently untracked.
    """

    @patch("core.reconciliation.Config.MAX_RISK_USD", 2.0)
    @patch("core.reconciliation.Config.RISK_PER_TRADE_PCT", 0.012)
    def test_occupied_trade_key_is_skipped_visibly_without_halting(self):
        occupied = {"trade_key": "ETH/USDT", "symbol": "ETH/USDT", "status": "OPEN"}
        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {}
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.halt_system_active = False
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=lambda: [
                {
                    "symbol": "ETH/USDT:USDT",
                    "contracts": 0.5,
                    "side": "long",
                    "entryPrice": 3000,
                }
            ],
            fetch_open_orders=lambda: [
                {
                    "id": "existing-sl",
                    "symbol": "ETH/USDT",
                    "type": "STOP_MARKET",
                    "side": "SELL",
                    "reduceOnly": True,
                    "amount": 0.5,
                    "stopPrice": 2998.0,
                    "clientOrderId": "S_EXISTING",
                }
            ],
            place_hard_sl=MagicMock(
                return_value=_valid_hard_sl_ack("ETH/USDT", "sell", 0.5, "duplicate-sl")
            ),
            fetch_ticker=lambda _symbol: {"last": 2950},
        )
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        with patch("core.reconciliation.append_execution_event") as events:
            real_classify = reconciliation_classify_adoption_stops

            def _classify(*args, **kwargs):
                # A concurrent writer takes the key after the DB snapshot and
                # before the retained-stop write: that is the conflict.
                bot.active_trades["ETH/USDT"] = occupied
                result = real_classify(*args, **kwargs)
                bot.active_trades["ETH/USDT"] = occupied
                return result

            with patch("core.reconciliation.classify_adoption_stops", _classify):
                reconcile_bootstrap_state(bot)

        self.assertIs(bot.active_trades["ETH/USDT"], occupied)
        bot.brain.save_active_trade_state.assert_not_called()
        bot.execution.place_hard_sl.assert_not_called()
        self.assertFalse(bot.halt_system_active)
        self.assertFalse(bot.is_paused)
        reasons = [
            call.args[1] for call in bot.brain.save_error_snapshot.call_args_list
        ]
        self.assertIn("BOOTSTRAP_ADOPTION_KEY_CONFLICT", reasons)
        names = [call.args[1] for call in events.call_args_list]
        self.assertIn("BOOTSTRAP_ADOPTION_KEY_CONFLICT", names)

    @patch("core.reconciliation.Config.MAX_RISK_USD", 2.0)
    @patch("core.reconciliation.Config.RISK_PER_TRADE_PCT", 0.012)
    def test_conflict_with_over_budget_retained_stop_still_halts(self):
        # T7/R1-bootstrap-conflict-overbudget-halt-skip: the conflict skips
        # only the occupied record; it must not swallow the budget enforcement.
        # A crossed budget target retains the most protective verified stop,
        # and when that retained stop is over budget the adoption still HALTs,
        # with the conflict record carrying a ``key_conflict`` marker.
        occupied = {"trade_key": "ETH/USDT", "symbol": "ETH/USDT", "status": "OPEN"}
        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {}
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.halt_system_active = False
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=lambda: [
                {
                    "symbol": "ETH/USDT:USDT",
                    "contracts": 0.5,
                    "side": "long",
                    "entryPrice": 3000,
                }
            ],
            fetch_open_orders=lambda: [
                {
                    "id": "existing-sl",
                    "symbol": "ETH/USDT",
                    "type": "STOP_MARKET",
                    "side": "SELL",
                    "reduceOnly": True,
                    "amount": 0.5,
                    "stopPrice": 2994.0,
                    "clientOrderId": "S_EXISTING",
                }
            ],
            place_hard_sl=MagicMock(),
            # Market below the budget target (2997.6): the target is crossed,
            # so the verified 2994 stop is retained, and its own risk
            # (0.5 * (3000 - 2994) = $3) exceeds the $1.2 budget.
            fetch_ticker=lambda _symbol: {"last": 2995},
        )
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        with patch("core.reconciliation.append_execution_event") as events:
            real_classify = reconciliation_classify_adoption_stops

            def _classify(*args, **kwargs):
                # A concurrent writer takes the key after the DB snapshot and
                # before the retained-stop write: that is the conflict.
                bot.active_trades["ETH/USDT"] = occupied
                result = real_classify(*args, **kwargs)
                bot.active_trades["ETH/USDT"] = occupied
                return result

            with patch("core.reconciliation.classify_adoption_stops", _classify):
                reconcile_bootstrap_state(bot)

        self.assertIs(bot.active_trades["ETH/USDT"], occupied)
        bot.brain.save_active_trade_state.assert_not_called()
        bot.execution.place_hard_sl.assert_not_called()
        self.assertTrue(bot.halt_system_active)
        self.assertTrue(bot.is_paused)
        self.assertTrue(bot.integrity_lock_active)
        snapshots = [
            (call.args[1], call.args[2])
            for call in bot.brain.save_error_snapshot.call_args_list
        ]
        self.assertIn("BOOTSTRAP_ADOPTION_KEY_CONFLICT", [r for r, _d in snapshots])
        self.assertIn("ADOPTION_RISK_BUDGET_EXCEEDED", [r for r, _d in snapshots])
        conflict_details = [
            d for r, d in snapshots if r == "BOOTSTRAP_ADOPTION_KEY_CONFLICT"
        ]
        self.assertTrue(conflict_details)
        self.assertIs(conflict_details[0].get("key_conflict"), True)
        halt_details = [d for r, d in snapshots if r == "ADOPTION_RISK_BUDGET_EXCEEDED"]
        self.assertTrue(halt_details)
        self.assertTrue(halt_details[0].get("protection_verified"))
        self.assertEqual(halt_details[0].get("retained_trigger"), 2994.0)
        self.assertEqual(halt_details[0].get("source"), "bootstrap_reconciliation")
        names = [call.args[1] for call in events.call_args_list]
        self.assertIn("BOOTSTRAP_ADOPTION_KEY_CONFLICT", names)
        self.assertIn("ADOPTION_RISK_BUDGET_EXCEEDED", names)

    @patch("core.reconciliation.Config.MAX_RISK_USD", 2.0)
    @patch("core.reconciliation.Config.RISK_PER_TRADE_PCT", 0.012)
    def test_conflict_with_within_budget_retained_stop_leaves_halt_inactive(self):
        # T8/R3-conflict-skip-coverage: the false branch of the conflict halt
        # is pinned explicitly. A within-budget retained stop on a contended
        # trade_key skips only the occupied record and leaves the system
        # running: no HALT flags and no budget-halt snapshot or event.
        occupied = {"trade_key": "ETH/USDT", "symbol": "ETH/USDT", "status": "OPEN"}
        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {}
        bot.balance = 100.0
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.halt_system_active = False
        bot.log = MagicMock()
        bot.execution = SimpleNamespace(
            fetch_positions=lambda: [
                {
                    "symbol": "ETH/USDT:USDT",
                    "contracts": 0.5,
                    "side": "long",
                    "entryPrice": 3000,
                }
            ],
            fetch_open_orders=lambda: [
                {
                    "id": "existing-sl",
                    "symbol": "ETH/USDT",
                    "type": "STOP_MARKET",
                    "side": "SELL",
                    "reduceOnly": True,
                    "amount": 0.5,
                    "stopPrice": 2998.0,
                    "clientOrderId": "S_EXISTING",
                }
            ],
            place_hard_sl=MagicMock(),
            # Within budget: the retained 2998 stop risks 0.5 * (3000 - 2998)
            # = $1, under the min(100 * 0.012, 2.0) = $1.2 budget.
            fetch_ticker=lambda _symbol: {"last": 2950},
        )
        bot.get_current_balance = lambda: 100.0
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )

        with patch("core.reconciliation.append_execution_event") as events:
            real_classify = reconciliation_classify_adoption_stops

            def _classify(*args, **kwargs):
                # A concurrent writer takes the key after the DB snapshot and
                # before the retained-stop write: that is the conflict.
                bot.active_trades["ETH/USDT"] = occupied
                result = real_classify(*args, **kwargs)
                bot.active_trades["ETH/USDT"] = occupied
                return result

            with patch("core.reconciliation.classify_adoption_stops", _classify):
                reconcile_bootstrap_state(bot)

        self.assertIs(bot.active_trades["ETH/USDT"], occupied)
        bot.brain.save_active_trade_state.assert_not_called()
        bot.execution.place_hard_sl.assert_not_called()
        self.assertFalse(bot.halt_system_active)
        self.assertFalse(bot.is_paused)
        self.assertFalse(bot.integrity_lock_active)
        reasons = [
            call.args[1] for call in bot.brain.save_error_snapshot.call_args_list
        ]
        self.assertIn("BOOTSTRAP_ADOPTION_KEY_CONFLICT", reasons)
        self.assertNotIn("ADOPTION_RISK_BUDGET_EXCEEDED", reasons)
        names = [call.args[1] for call in events.call_args_list]
        self.assertIn("BOOTSTRAP_ADOPTION_KEY_CONFLICT", names)
        self.assertNotIn("ADOPTION_RISK_BUDGET_EXCEEDED", names)


if __name__ == "__main__":
    unittest.main()
