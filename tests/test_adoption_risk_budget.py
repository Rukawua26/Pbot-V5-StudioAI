"""T2/S2-S3: external REAL adoption bounded by the combined risk budget.

Both adoption paths (wallet sync and bootstrap reconciliation) must derive the
protective stop from `combined_risk_budget_usd` instead of a literal +/-5% or an
unbounded ATR distance. Existing verifiable protection is retained, a weaker
stop is only cancelled after the replacement ACK is validated, and exposure that
cannot fit the budget keeps verifiable protection plus HALT for manual review.
"""

import unittest
from threading import RLock
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from config import Config
from core.bot_wallet_sync import _adoption_boundary_open, sync_wallet
from core.config.operational import OperationalConfig
from core.reconciliation import plan_adoption_stop, reconcile_bootstrap_state
from core.time_utils import monotonic_now

# Pinned financial inputs for every test in this module (never the local .env).
RISK_FRACTION = 0.005  # 0.5% of balance
MAX_RISK_USD = 5.0
BALANCE = 1000.0
BUDGET_USD = 5.0

BUDGET_EVENT = "ADOPTION_RISK_BUDGET_EXCEEDED"


def _hard_sl_ack(symbol, order_side, amount, order_id, stop_price):
    return {
        "id": order_id,
        "symbol": symbol,
        "type": "STOP_MARKET",
        "side": str(order_side).lower(),
        "amount": amount,
        "status": "open",
        "info": {"reduceOnly": True},
        "stopPrice": stop_price,
    }


def _markets(tick, symbol="BTC/USDT"):
    return {
        symbol: {
            "info": {"filters": [{"filterType": "PRICE_FILTER", "tickSize": str(tick)}]}
        }
    }


def _stop_order(order_id, symbol, position_side, amount, trigger, client_order_id=None):
    order = {
        "id": order_id,
        "symbol": symbol,
        "type": "STOP_MARKET",
        "side": "SELL" if str(position_side).upper() == "BUY" else "BUY",
        "reduceOnly": True,
        "amount": amount,
        "stopPrice": trigger,
    }
    if client_order_id is not None:
        order["clientOrderId"] = client_order_id
    return order


def _events(event_mock):
    return [(call.args[1], call.args[2]) for call in event_mock.call_args_list]


def _budget_events(event_mock):
    return [payload for name, payload in _events(event_mock) if name == BUDGET_EVENT]


class _BudgetTestBase(unittest.TestCase):
    """Pins config, telemetry and notifications for every test."""

    def _pin(self, paper_mode=False):
        for target, attr, value in (
            (Config, "MAX_RISK_USD", MAX_RISK_USD),
            (Config, "RISK_PER_TRADE_PCT", RISK_FRACTION),
            (Config, "PAPER_MODE", paper_mode),
            (OperationalConfig, "ORPHAN_ADOPTION_MIN_SIZE_USD", 10.0),
            (OperationalConfig, "ORPHAN_ADOPTION_MAX_SIZE_USD", 100000.0),
        ):
            patcher = patch.object(target, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.wallet_events = self._patch_module_mock(
            "core.bot_wallet_sync.append_execution_event"
        )
        self.bootstrap_events = self._patch_module_mock(
            "core.reconciliation.append_execution_event"
        )
        self._patch_module_mock("core.bot_wallet_sync.send_telegram_msg")
        self._patch_module_mock("core.reconciliation.send_telegram_msg")

    def _patch_module_mock(self, target):
        patcher = patch(target)
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        return mock

    def _assert_entry_blocked(self, bot):
        self.assertTrue(bot.is_paused)
        self.assertTrue(bot.integrity_lock_active)
        self.assertTrue(bot.halt_system_active)


class _StopPlannerScenarios:
    """T5b: the budget planner never yields an unplaceable or false-halting stop.

    Shared by both adoption paths; each subclass provides ``_build``/``_run``/
    ``_events``. A trustworthy reference price (``mark``) is passed explicitly.
    """

    def _scenario(
        self,
        *,
        entry=100.0,
        amount=10.0,
        side="long",
        stop=None,
        mark=None,
        tick=0.01,
        balance=BALANCE,
        max_risk=MAX_RISK_USD,
        place=None,
        reject_2021=False,
        no_reference=False,
        stop_amount=None,
    ):
        self._pin()
        if max_risk != MAX_RISK_USD:
            patcher = patch.object(Config, "MAX_RISK_USD", max_risk)
            patcher.start()
            self.addCleanup(patcher.stop)
        orders = []
        if stop is not None:
            holder = "BUY" if side == "long" else "SELL"
            orders = [
                _stop_order("sl-ext", "BTC/USDT", holder, stop_amount or amount, stop)
            ]
        if reject_2021 and place is None:
            place = MagicMock(return_value=None)
        extra = self._NO_REFERENCE_KWARGS if no_reference else {}
        bot, calls = self._build(
            entry=entry,
            amount=amount,
            position_side=side,
            open_orders=orders,
            tick=tick,
            balance=balance,
            mark=mark,
            place=place,
            **extra,
        )
        if reject_2021:
            bot.execution.last_hard_sl_error = "-2021 Order would immediately trigger"
        saved_sl = []
        bot.brain.save_active_trade_state.side_effect = lambda _key, state: (
            saved_sl.append(state.get("sl")) or True
        )
        bot.saved_sl = saved_sl
        with patch(
            "core.bot_wallet_sync._emergency_market_close_unprotected"
        ) as emergency_close:
            self._run(bot)
        bot.emergency_close = emergency_close
        return bot, calls

    def _assert_retained_and_halted(self, bot, calls):
        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(calls, [])
        bot.execution.place_hard_sl.assert_not_called()
        bot.execution.cancel_order.assert_not_called()
        self.assertEqual(trade["sl_exchange_order_id"], "sl-ext")
        self.assertEqual(trade["status"], "OPEN")
        self._assert_entry_blocked(bot)
        payloads = _budget_events(self._events())
        self.assertEqual(len(payloads), 1)
        self.assertTrue(payloads[0]["protection_verified"])

    def _assert_retained_in_budget(self, bot, calls):
        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(calls, [])
        bot.execution.place_hard_sl.assert_not_called()
        bot.execution.cancel_order.assert_not_called()
        self.assertEqual(trade["sl_exchange_order_id"], "sl-ext")
        self.assertFalse(bot.halt_system_active)
        self.assertFalse(bot.is_paused)
        self.assertEqual(_budget_events(self._events()), [])

    def test_nonpositive_budget_target_is_bounded_to_a_positive_stop(self):
        # entry 100 x 0.2 with a $20 budget: the raw budget stop is 0 (< 0 for
        # smaller sizes). Pre-T2 the wallet stop was a positive 95.
        bot, calls = self._scenario(
            amount=0.2, balance=4000.0, max_risk=20.0, mark=100.0
        )
        trade = bot.active_trades["BTC/USDT"]
        # The repair path replaces an invalid stop with its own 0.5% default, so
        # the stop recorded at adoption time is what proves the planner bound.
        self.assertGreater(min(bot.saved_sl), 0.0)
        self.assertGreater(trade["sl"], 0.0)
        self.assertLessEqual((100.0 - trade["sl"]) * 0.2, 20.0 + 1e-9)
        self.assertEqual(calls, [("place", trade["sl"])])
        self.assertEqual(trade["status"], "OPEN")
        self.assertFalse(bot.halt_system_active)

    def test_crossed_budget_target_keeps_verified_existing_stop_and_halts(self):
        for side, mark, stop in (("long", 99.0, 98.5), ("short", 101.0, 101.5)):
            with self.subTest(side=side):
                bot, calls = self._scenario(side=side, mark=mark, stop=stop)
                self._assert_retained_and_halted(bot, calls)

    def test_crossed_budget_target_without_protection_keeps_failsafe(self):
        bot, _calls = self._scenario(mark=99.0, place=MagicMock(return_value=None))
        trade = bot.active_trades["BTC/USDT"]
        self.assertIn(trade["status"], {"HARD_SL_UNPROTECTED", "ADOPTED_UNPROTECTED"})
        self.assertFalse(trade.get("sl_exchange_order_id"))
        self._assert_entry_blocked(bot)
        payloads = _budget_events(self._events())
        self.assertEqual(len(payloads), 1)
        self.assertFalse(payloads[0]["protection_verified"])

    def test_profitable_retained_stop_is_not_an_over_budget_halt(self):
        for side, mark, stop in (("long", 101.0, 100.1), ("short", 99.0, 99.9)):
            with self.subTest(side=side):
                bot, calls = self._scenario(
                    side=side, amount=100.0, tick=0.1, mark=mark, stop=stop
                )
                self._assert_retained_in_budget(bot, calls)

    def test_on_grid_stop_within_budget_is_placed_without_halt(self):
        # entry 100.005, tick 0.01, qty 100, budget $0.50: 100.00 is on the
        # grid, placeable (market 101) and costs exactly the budget.
        for side, entry, mark, stop in (
            ("long", 100.005, 101.0, 100.0),
            ("short", 99.995, 99.0, 100.0),
        ):
            with self.subTest(side=side, existing=False):
                bot, calls = self._scenario(
                    side=side, entry=entry, amount=100.0, balance=100.0, mark=mark
                )
                self.assertEqual(calls, [("place", stop)])
                self.assertFalse(bot.halt_system_active)
                self.assertEqual(_budget_events(self._events()), [])
        for side, entry, mark in (("long", 100.005, 101.0), ("short", 99.995, 99.0)):
            with self.subTest(side=side, existing=True):
                bot, calls = self._scenario(
                    side=side,
                    entry=entry,
                    amount=100.0,
                    balance=100.0,
                    mark=mark,
                    stop=100.0,
                )
                self._assert_retained_in_budget(bot, calls)

    def test_rejected_replacement_never_discards_verified_existing_stop(self):
        # Pre-existing S3 gap (R3-crossed-budget-stop): the replacement is
        # rejected (-2021) while a full-size stop is in the book. That stop is
        # the protection: recorded with its real trigger, never closed over or
        # cancelled, and the exposure HALTs for manual resolution. Without a
        # reference, and with a reference that wrongly says "not crossed"
        # (mark price is not the last price the exchange triggers on).
        for side, stop, mark in (("long", 98.5, 101.0), ("short", 101.5, 99.0)):
            for label, kwargs in (
                ("no_reference", {"no_reference": True}),
                ("mark_not_crossed", {"mark": mark}),
            ):
                with self.subTest(side=side, reference=label):
                    bot, calls = self._scenario(
                        side=side, stop=stop, reject_2021=True, **kwargs
                    )
                    trade = bot.active_trades["BTC/USDT"]
                    self.assertEqual(calls, [])
                    bot.emergency_close.assert_not_called()
                    bot.execution.cancel_order.assert_not_called()
                    self.assertEqual(trade["sl_exchange_order_id"], "sl-ext")
                    self.assertEqual(trade["sl"], stop)
                    self.assertEqual(trade["status"], "OPEN")
                    self._assert_entry_blocked(bot)
                    payloads = _budget_events(self._events())
                    self.assertEqual(len(payloads), 1)
                    self.assertTrue(payloads[0]["protection_verified"])
                    self.assertEqual(payloads[0]["retained_trigger"], stop)
                    self.assertGreater(payloads[0]["nominal_risk_usd"], BUDGET_USD)

    def test_rejected_replacement_without_verified_stop_keeps_failsafe(self):
        # No stop, or a stop that does not cover the whole position, is not
        # verified protection: today's emergency fail-safe is unchanged.
        for label, kwargs in (
            ("no_stop", {}),
            ("partial_stop", {"stop": 98.5, "stop_amount": 5.0}),
        ):
            with self.subTest(case=label):
                bot, _calls = self._scenario(
                    reject_2021=True, no_reference=True, **kwargs
                )
                trade = bot.active_trades["BTC/USDT"]
                self.assertEqual(bot.emergency_close.call_count, self._EMERGENCY_CLOSES)
                if self._FAILSAFE_STATUS:
                    self.assertEqual(trade["status"], self._FAILSAFE_STATUS)
                if label == "no_stop":
                    self.assertFalse(trade.get("sl_exchange_order_id"))
                if self._FAILSAFE_STATUS:
                    self._assert_entry_blocked(bot)
                bot.execution.cancel_order.assert_not_called()


class WalletAdoptionRiskBudgetTest(_StopPlannerScenarios, _BudgetTestBase):
    """core.bot_wallet_sync.sync_wallet adoption path (section C)."""

    def _wallet_bot(
        self,
        *,
        entry=100.0,
        amount=10.0,
        position_side="long",
        open_orders=(),
        place=None,
        tick=0.01,
        balance=BALANCE,
        mark=None,
    ):
        calls = []
        positions = [
            {
                "symbol": "BTC/USDT:USDT",
                "contracts": amount,
                "side": position_side,
                "entryPrice": entry,
                "unrealizedPnl": 0.0,
                "info": {},
            }
        ]
        if mark is not None:
            positions[0]["markPrice"] = mark

        def _default_place(symbol, side, qty, stop_price, **_kwargs):
            calls.append(("place", float(stop_price)))
            sl_side = "sell" if str(side).upper() == "BUY" else "buy"
            return _hard_sl_ack(symbol, sl_side, qty, "sl-new", float(stop_price))

        def _cancel(symbol, order_id):
            calls.append(("cancel", str(order_id)))

        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.balance_lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {}
        bot.balance = balance
        bot.get_current_balance = lambda: balance
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.halt_system_active = False
        bot.log = MagicMock()
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(return_value=True),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )
        bot.execution = SimpleNamespace(
            exchange=SimpleNamespace(markets=_markets(tick)),
            fetch_positions=lambda: positions,
            fetch_open_orders=lambda _symbol=None: list(open_orders),
            place_hard_sl=place
            if place is not None
            else MagicMock(side_effect=_default_place),
            cancel_order=MagicMock(side_effect=_cancel),
        )
        return bot, calls

    _build = _wallet_bot
    _NO_REFERENCE_KWARGS: dict = {}
    # The -2021 rejection reaches the wallet's emergency market close.
    _EMERGENCY_CLOSES = 1
    _FAILSAFE_STATUS = None  # the (mocked) close owns the final state

    def _run(self, bot):
        sync_wallet(bot)

    def _events(self):
        return self.wallet_events

    def test_adoption_stop_fits_combined_risk_budget(self):
        self._pin()
        bot, calls = self._wallet_bot()

        sync_wallet(bot)

        trade = bot.active_trades["BTC/USDT"]
        self.assertAlmostEqual(trade["sl"], 99.5, places=6)
        self.assertEqual(calls, [("place", 99.5)])
        self.assertEqual(trade["sl_exchange_order_id"], "sl-new")
        self.assertEqual(trade["status"], "OPEN")
        nominal_risk = abs(trade["entry"] - trade["sl"]) * trade["amount"]
        self.assertLessEqual(nominal_risk, BUDGET_USD + 1e-9)
        self.assertFalse(bot.halt_system_active)

    def test_adoption_over_budget_halts_with_protection_retained(self):
        self._pin()
        bot, calls = self._wallet_bot(
            amount=100.0,
            open_orders=[_stop_order("sl-existing", "BTC/USDT", "BUY", 100.0, 99.9)],
            tick=0.1,
        )

        sync_wallet(bot)

        trade = bot.active_trades["BTC/USDT"]
        # Tightest placeable stop is one tick from entry; even there risk > budget.
        self.assertAlmostEqual(trade["sl"], 99.9, places=6)
        self.assertGreater(
            abs(trade["entry"] - trade["sl"]) * trade["amount"], BUDGET_USD
        )
        self.assertEqual(calls, [])
        self.assertEqual(trade["sl_exchange_order_id"], "sl-existing")
        self._assert_entry_blocked(bot)
        payloads = _budget_events(self.wallet_events)
        self.assertEqual(len(payloads), 1)
        payload = payloads[0]
        self.assertEqual(payload["symbol"], "BTC/USDT")
        self.assertAlmostEqual(payload["required_stop"], 99.95, places=6)
        self.assertAlmostEqual(payload["achievable_stop"], 99.9, places=6)
        self.assertAlmostEqual(payload["budget_usd"], BUDGET_USD, places=6)
        self.assertTrue(payload["protection_verified"])
        bot.brain.save_error_snapshot.assert_any_call("BTC/USDT", BUDGET_EVENT, payload)

    def test_unverifiable_protection_keeps_emergency_failsafe(self):
        self._pin()
        bot, _calls = self._wallet_bot(place=MagicMock(return_value=None))

        sync_wallet(bot)

        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(trade["status"], "HARD_SL_UNPROTECTED")
        self.assertFalse(trade.get("sl_exchange_order_id"))
        self._assert_entry_blocked(bot)
        halt_payloads = [
            payload
            for name, payload in _events(self.wallet_events)
            if name == "WALLET_SYNC_HALT"
        ]
        self.assertEqual(len(halt_payloads), 1)
        self.assertEqual(
            halt_payloads[0]["reason"], "HARD_SL_ATTACH_FAILED_UNPROTECTED"
        )
        self.assertEqual(halt_payloads[0]["symbol"], "BTC/USDT")
        self.assertEqual(_budget_events(self.wallet_events), [])

    def test_existing_stronger_stop_is_not_replaced(self):
        self._pin()
        bot, calls = self._wallet_bot(
            open_orders=[_stop_order("sl-tighter", "BTC/USDT", "BUY", 10.0, 99.55)]
        )

        sync_wallet(bot)

        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(calls, [])
        self.assertEqual(trade["sl_exchange_order_id"], "sl-tighter")
        bot.execution.cancel_order.assert_not_called()
        self.assertFalse(bot.halt_system_active)

    def test_replacement_validated_before_superseded_cancel(self):
        self._pin()
        bot, calls = self._wallet_bot(
            open_orders=[_stop_order("sl-stale", "BTC/USDT", "BUY", 10.0, 96.0)]
        )

        sync_wallet(bot)

        self.assertEqual(calls, [("place", 99.5), ("cancel", "sl-stale")])
        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(trade["sl_exchange_order_id"], "sl-new")
        self.assertEqual(trade["status"], "OPEN")

    def test_external_tighter_stop_with_client_order_id_is_retained(self):
        # Retention is decided by the TRIGGER LEVEL: every manually placed
        # Binance order carries its own clientOrderId, and that identity must
        # not turn a stronger external stop into a superseded one.
        self._pin()
        bot, calls = self._wallet_bot(
            open_orders=[
                _stop_order(
                    "sl-manual",
                    "BTC/USDT",
                    "BUY",
                    10.0,
                    99.55,
                    client_order_id="MANUAL-STOP-1",
                )
            ]
        )

        sync_wallet(bot)

        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(calls, [])
        bot.execution.place_hard_sl.assert_not_called()
        bot.execution.cancel_order.assert_not_called()
        self.assertEqual(trade["sl_exchange_order_id"], "sl-manual")
        self.assertEqual(trade["sl_client_order_id"], "MANUAL-STOP-1")
        self.assertEqual(trade["status"], "OPEN")
        self.assertFalse(bot.halt_system_active)

    def test_all_superseded_stops_cancelled_after_validated_place(self):
        # Three weak stops isolate the rule: the stop owned by the repair path is
        # cancelled there, so two stops could not expose a cancel that only
        # reaches the first superseded order.
        self._pin()
        bot, calls = self._wallet_bot(
            open_orders=[
                _stop_order("sl-weak-a", "BTC/USDT", "BUY", 10.0, 96.0),
                _stop_order("sl-weak-b", "BTC/USDT", "BUY", 10.0, 95.0),
                _stop_order("sl-weak-c", "BTC/USDT", "BUY", 10.0, 94.0),
            ]
        )

        sync_wallet(bot)

        self.assertEqual(calls[0], ("place", 99.5))
        self.assertEqual(
            sorted(calls[1:]),
            [
                ("cancel", "sl-weak-a"),
                ("cancel", "sl-weak-b"),
                ("cancel", "sl-weak-c"),
            ],
        )
        self.assertEqual(bot.execution.cancel_order.call_count, 3)
        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(trade["sl_exchange_order_id"], "sl-new")
        self.assertEqual(trade["status"], "OPEN")

    def test_close_trade_between_adoption_and_protection_places_nothing(self):
        # Section C persists the adopted record under bot.lock; section D protects
        # it outside that lock, so a close_trade can land in between.
        self._pin()
        bot, calls = self._wallet_bot()
        closed = []

        def _save(trade_key, state):
            if not closed:
                closed.append(trade_key)
                bot.active_trades.pop(trade_key, None)
                bot.brain.delete_active_trade_state(trade_key)
            return True

        bot.brain.save_active_trade_state = MagicMock(side_effect=_save)

        sync_wallet(bot)

        self.assertEqual(closed, ["BTC/USDT"])
        self.assertEqual(calls, [])
        bot.execution.place_hard_sl.assert_not_called()
        self.assertNotIn("BTC/USDT", bot.active_trades)
        saved = [
            call.args[0] for call in bot.brain.save_active_trade_state.call_args_list
        ]
        self.assertEqual(saved, ["BTC/USDT"])
        bot.brain.delete_active_trade_state.assert_called_once_with("BTC/USDT")
        self.assertFalse(bot.is_paused)
        self.assertFalse(bot.halt_system_active)

    def test_close_trade_during_section_d_network_read_places_nothing(self):
        # The window is re-validated at EVERY network/write boundary, not once:
        # a close_trade completing during the adoption's exchange read must stop
        # the protection instead of placing an orphan stop and resurrecting the
        # deleted row as OPEN (next sync: LOCAL_TRADE_MISSING_BUT_PROTECTION_EXISTS).
        self._pin()
        bot, calls = self._wallet_bot(
            open_orders=[_stop_order("sl-weak", "BTC/USDT", "BUY", 10.0, 96.0)]
        )
        closed = []

        def _fetch_open_orders(_symbol=None):
            if not closed:
                closed.append("BTC/USDT")
                bot.active_trades.pop("BTC/USDT", None)
                bot.brain.delete_active_trade_state("BTC/USDT")
            return [_stop_order("sl-weak", "BTC/USDT", "BUY", 10.0, 96.0)]

        bot.execution.fetch_open_orders = MagicMock(side_effect=_fetch_open_orders)

        sync_wallet(bot)

        self.assertEqual(closed, ["BTC/USDT"])
        self.assertEqual(calls, [])
        bot.execution.place_hard_sl.assert_not_called()
        bot.execution.cancel_order.assert_not_called()
        self.assertNotIn("BTC/USDT", bot.active_trades)
        self.assertEqual(bot.brain.save_active_trade_state.call_count, 1)
        bot.brain.delete_active_trade_state.assert_called_once_with("BTC/USDT")

    def test_status_change_during_section_d_network_read_stops_write(self):
        # Same boundary, status variant: the record still exists but a close
        # moved it out of OPEN while the adoption read was in flight.
        self._pin()
        bot, calls = self._wallet_bot(
            open_orders=[_stop_order("sl-weak", "BTC/USDT", "BUY", 10.0, 96.0)]
        )
        closed = []

        def _fetch_open_orders(_symbol=None):
            if not closed:
                closed.append("BTC/USDT")
                bot.active_trades["BTC/USDT"]["status"] = "CLOSED"
            return [_stop_order("sl-weak", "BTC/USDT", "BUY", 10.0, 96.0)]

        bot.execution.fetch_open_orders = MagicMock(side_effect=_fetch_open_orders)

        sync_wallet(bot)

        self.assertEqual(closed, ["BTC/USDT"])
        self.assertEqual(calls, [])
        bot.execution.place_hard_sl.assert_not_called()
        bot.execution.cancel_order.assert_not_called()
        self.assertEqual(bot.brain.save_active_trade_state.call_count, 1)

    def test_close_trade_after_post_place_guard_is_not_resurrected(self):
        # Residual window: the post-place identity check and its save share ONE
        # bot.lock acquisition (bot.db_lock nested, ascending order), so a
        # close_trade completing between the guard returning and the save can
        # neither re-write the deleted row as OPEN nor cancel stops for it.
        self._pin()
        bot, _calls = self._wallet_bot(
            open_orders=[_stop_order("sl-weak", "BTC/USDT", "BUY", 10.0, 96.0)]
        )
        saved = []

        def _save(trade_key, state):
            saved.append((trade_key, dict(state)))
            return True

        bot.brain.save_active_trade_state = MagicMock(side_effect=_save)
        real = _adoption_boundary_open

        def _close_after_guard(b, key, symbol, trade, boundary):
            value = real(b, key, symbol, trade, boundary)
            if boundary == "tras colocar el HARD SL" and "BTC/USDT" in b.active_trades:
                bot.active_trades.pop("BTC/USDT", None)
                bot.brain.delete_active_trade_state("BTC/USDT")
            return value

        with patch(
            "core.bot_wallet_sync._adoption_boundary_open",
            side_effect=_close_after_guard,
        ):
            sync_wallet(bot)

        bot.execution.place_hard_sl.assert_called_once()
        # Section C adoption + the guarded owned-stop persist (T5c) + the
        # pending clientOrderId reservation; never the post-place save of a
        # trade that was closed in the gap.
        self.assertEqual(
            [key for key, _state in saved],
            ["BTC/USDT", "BTC/USDT", "BTC/USDT"],
        )
        self.assertNotIn(
            "sl-new", [state.get("sl_exchange_order_id") for _key, state in saved]
        )
        self.assertNotIn("BTC/USDT", bot.active_trades)
        bot.brain.delete_active_trade_state.assert_called_once_with("BTC/USDT")
        bot.execution.cancel_order.assert_not_called()
        messages = [str(call.args[0]) for call in bot.log.call_args_list if call.args]
        self.assertTrue(
            any(
                "trade cerrado durante la colocación del HARD SL" in m for m in messages
            )
        )
        # T5c (R3-orphan-inflight-stop): the accepted stop must not stay in the
        # book unowned. This fixture's close does not flatten the exchange
        # position, so reconciliation is ambiguous and fails closed: HALT +
        # manual-reconciliation record, never a blind cancel.
        self._assert_entry_blocked(bot)
        reasons = [
            call.args[2].get("reason")
            for call in bot.brain.save_error_snapshot.call_args_list
        ]
        self.assertIn("ORPHAN_INFLIGHT_STOP_EXPOSURE_STILL_OPEN", reasons)

    def test_trade_no_longer_open_is_not_protected(self):
        self._pin()
        bot, calls = self._wallet_bot()

        def _save(trade_key, state):
            state["status"] = "CLOSED"
            return True

        bot.brain.save_active_trade_state = MagicMock(side_effect=_save)

        sync_wallet(bot)

        self.assertEqual(calls, [])
        bot.execution.place_hard_sl.assert_not_called()
        saved = [
            call.args[0] for call in bot.brain.save_active_trade_state.call_args_list
        ]
        self.assertEqual(saved, ["BTC/USDT"])

    def test_invalid_replacement_keeps_superseded_protection(self):
        self._pin()
        invalid_ack = MagicMock(
            side_effect=lambda symbol, side, qty, stop_price, **_kwargs: _hard_sl_ack(
                symbol,
                "sell" if str(side).upper() == "BUY" else "buy",
                qty,
                "sl-bad",
                90.0,
            )
        )
        bot, calls = self._wallet_bot(
            open_orders=[_stop_order("sl-stale", "BTC/USDT", "BUY", 10.0, 96.0)],
            place=invalid_ack,
        )

        sync_wallet(bot)

        self.assertEqual(calls, [])
        invalid_ack.assert_called_once()
        self.assertEqual(invalid_ack.call_args.args[3], 99.5)
        bot.execution.cancel_order.assert_not_called()
        trade = bot.active_trades["BTC/USDT"]
        # The invalid ACK is never credited; the verified full-size stale stop
        # stays as THE protection (its own id and trigger) and the exposure HALTs.
        self.assertEqual(trade["status"], "OPEN")
        self.assertEqual(trade["sl_exchange_order_id"], "sl-stale")
        self.assertEqual(trade["sl"], 96.0)
        self._assert_entry_blocked(bot)
        self.assertEqual(len(_budget_events(self.wallet_events)), 1)

    def test_over_budget_unverifiable_protection_keeps_failsafe(self):
        self._pin()
        bot, _calls = self._wallet_bot(
            amount=100.0, place=MagicMock(return_value=None), tick=0.1
        )

        sync_wallet(bot)

        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(trade["status"], "HARD_SL_UNPROTECTED")
        self._assert_entry_blocked(bot)
        payloads = _budget_events(self.wallet_events)
        self.assertEqual(len(payloads), 1)
        self.assertFalse(payloads[0]["protection_verified"])
        self.assertTrue(trade.get("adoption_risk_budget_exceeded"))

    def test_over_budget_failed_replacement_reports_unverified_protection(self):
        # R3-false-protection-report: a 100-unit position, a one-unit existing
        # stop and a failed replacement leave the trade HARD_SL_UNPROTECTED; the
        # mere presence of the weak stop id is NOT verified coverage.
        self._pin()
        bot, _calls = self._wallet_bot(
            amount=100.0,
            tick=0.1,
            open_orders=[_stop_order("sl-weak", "BTC/USDT", "BUY", 1.0, 96.0)],
            place=MagicMock(return_value=None),
        )
        bot.execution.last_hard_sl_error = "Connection reset while placing"

        sync_wallet(bot)

        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(trade["status"], "HARD_SL_UNPROTECTED")
        self.assertEqual(trade["sl_exchange_order_id"], "sl-weak")
        self._assert_entry_blocked(bot)
        payloads = _budget_events(self.wallet_events)
        self.assertEqual(len(payloads), 1)
        self.assertFalse(payloads[0]["protection_verified"])
        self.assertIsNone(payloads[0]["retained_trigger"])
        self.assertEqual(payloads[0]["nominal_risk_basis"], "planned_target")

    def test_retained_within_budget_stop_records_real_trigger_as_sl(self):
        # R4-retained-within-budget-sl-target-asymmetry: the wallet's
        # classification-retained branch kept the planned budget target instead
        # of the retained trigger; it must record the real trigger like the
        # other two retention sites (bootstrap retain, wallet fallback).
        self._pin()
        bot, _calls = self._wallet_bot(
            open_orders=[_stop_order("sl-ext", "BTC/USDT", "BUY", 10.0, 99.55)]
        )

        sync_wallet(bot)

        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(trade["sl_exchange_order_id"], "sl-ext")
        self.assertEqual(trade["sl"], 99.55)
        self.assertFalse(trade.get("adoption_risk_budget_exceeded"))
        self.assertFalse(bot.halt_system_active)

    def test_rejected_replacement_over_budget_on_kept_stop_marks_the_trade(self):
        # R4-retained-halt-flag-not-propagated (wallet): the plan target fits
        # the budget but the kept fallback stop does not; the saved record must
        # carry the per-trade over-budget marker, not only the HALT event.
        self._pin()
        bot, _calls = self._wallet_bot(
            open_orders=[_stop_order("sl-ext", "BTC/USDT", "BUY", 10.0, 96.0)],
            place=MagicMock(return_value=None),
        )
        bot.execution.last_hard_sl_error = "-2021 Order would immediately trigger"

        sync_wallet(bot)

        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(trade["sl_exchange_order_id"], "sl-ext")
        self.assertEqual(trade["sl"], 96.0)
        self.assertTrue(trade.get("adoption_risk_budget_exceeded"))
        payloads = _budget_events(self.wallet_events)
        self.assertEqual(len(payloads), 1)
        self.assertTrue(payloads[0]["protection_verified"])
        self.assertEqual(payloads[0]["retained_trigger"], 96.0)

    def test_paper_mode_adopts_nothing(self):
        self._pin()
        bot, calls = self._wallet_bot()
        bot.execution.fetch_positions = MagicMock()
        with patch.object(Config, "PAPER_MODE", True):
            sync_wallet(bot)

        bot.execution.fetch_positions.assert_not_called()
        self.assertEqual(bot.active_trades, {})
        self.assertEqual(calls, [])
        self.assertFalse(bot.halt_system_active)

    def test_shadow_trade_is_not_adopted(self):
        self._pin()
        bot, calls = self._wallet_bot()
        shadow_trade = {
            "trade_key": "BTC/USDT",
            "symbol": "BTC/USDT",
            "side": "BUY",
            "entry": 100.0,
            "amount": 10.0,
            "sl": 95.0,
            "is_shadow": True,
            "open_time": "2026-01-01T00:00:00+00:00",
        }
        bot.active_trades["BTC/USDT"] = shadow_trade

        sync_wallet(bot)

        self.assertEqual(set(bot.active_trades), {"BTC/USDT"})
        self.assertEqual(bot.active_trades["BTC/USDT"], shadow_trade)
        self.assertEqual(calls, [])
        bot.execution.place_hard_sl.assert_not_called()
        bot.brain.save_active_trade_state.assert_not_called()
        self.assertFalse(bot.halt_system_active)


class BootstrapAdoptionRiskBudgetTest(_StopPlannerScenarios, _BudgetTestBase):
    """core.reconciliation.reconcile_bootstrap_state adoption path (Caso 1)."""

    def test_retained_stop_write_shares_one_ascending_lock_pair(self):
        # R4-bootstrap-retain-two-phase-write: active_trades write and the DB
        # save share ONE bot.lock acquisition with bot.db_lock nested inside
        # (T5a discipline), so no reader can observe the in-memory record
        # without its persisted row.
        self._pin()
        bot, _calls = self._bootstrap_bot(
            open_orders=[_stop_order("sl-ext", "BTC/USDT", "BUY", 10.0, 99.55)]
        )
        held = []

        def _probe(_key, _state):
            held.append((bot.lock._is_owned(), bot.db_lock._is_owned()))
            return True

        bot.brain.save_active_trade_state = MagicMock(side_effect=_probe)

        reconcile_bootstrap_state(bot)

        self.assertEqual(held, [(True, True)])
        self.assertEqual(
            bot.active_trades["BTC/USDT"]["sl_exchange_order_id"], "sl-ext"
        )

    def test_bootstrap_placement_exception_fails_closed_even_with_fallback_stop(self):
        # R4-ambiguous-placement-exception-degrades-open: an exception (unknown
        # outcome, e.g. a network timeout whose stop may have been accepted) is
        # NOT an explicit rejection; it must keep the fail-safe + integrity halt
        # + ORPHAN_HARD_SL_ATTACH_EXCEPTION snapshot instead of degrading to a
        # retained-fallback OPEN record.
        self._pin()
        bot, _calls = self._bootstrap_bot(
            open_orders=[_stop_order("sl-ext", "BTC/USDT", "BUY", 10.0, 96.0)],
            place=MagicMock(side_effect=RuntimeError("network timeout")),
        )

        reconcile_bootstrap_state(bot)

        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(trade["status"], "ADOPTED_UNPROTECTED")
        self.assertIsNone(trade.get("sl_exchange_order_id"))
        self._assert_entry_blocked(bot)
        reasons = [
            call.args[1] for call in bot.brain.save_error_snapshot.call_args_list
        ]
        self.assertIn("ORPHAN_HARD_SL_ATTACH_EXCEPTION", reasons)

    def test_rejected_replacement_within_budget_records_real_trigger_as_sl(self):
        # A weaker stop that is still within budget is kept when the tighter
        # replacement is rejected; `sl` must be its real trigger, or the next
        # wallet cycle sees an uncovered `sl` and flattens a protected position.
        self._pin()
        with patch.object(Config, "MAX_RISK_USD", 50.0):
            bot, _ = self._bootstrap_bot(
                open_orders=[_stop_order("sl-ext", "BTC/USDT", "BUY", 10.0, 96.0)],
                balance=10000.0,
            )
            bot.execution.place_hard_sl = MagicMock(return_value=None)
            reconcile_bootstrap_state(bot)
        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(trade["status"], "OPEN")
        self.assertEqual(trade["sl_exchange_order_id"], "sl-ext")
        self.assertEqual(trade["sl"], 96.0)

    def _bootstrap_bot(
        self,
        *,
        entry=100.0,
        amount=10.0,
        position_side="long",
        open_orders=(),
        place=None,
        tick=0.01,
        balance=BALANCE,
        mark=None,
        ticker_fails=False,
    ):
        calls = []
        positions = [
            {
                "symbol": "BTC/USDT:USDT",
                "contracts": amount,
                "side": position_side,
                "entryPrice": entry,
            }
        ]

        def _default_place(symbol, side, qty, stop_price, **_kwargs):
            calls.append(("place", float(stop_price)))
            return _hard_sl_ack(
                symbol,
                "sell" if str(side).upper() == "BUY" else "buy",
                qty,
                "sl-new",
                float(stop_price),
            )

        def _cancel(symbol, order_id):
            calls.append(("cancel", str(order_id)))

        bot = SimpleNamespace()
        bot.lock = RLock()
        bot.db_lock = RLock()
        bot.active_trades = {}
        bot.balance = balance
        bot.get_current_balance = MagicMock(return_value=balance)
        bot.is_paused = False
        bot.integrity_lock_active = False
        bot.halt_system_active = False
        bot.log = MagicMock()
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(return_value=True),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )
        bot.execution = SimpleNamespace(
            exchange=SimpleNamespace(markets=_markets(tick)),
            fetch_positions=MagicMock(return_value=positions),
            fetch_open_orders=MagicMock(return_value=list(open_orders)),
            fetch_ticker=MagicMock(side_effect=RuntimeError("ticker down"))
            if ticker_fails
            else MagicMock(return_value={"last": entry if mark is None else mark}),
            place_hard_sl=place
            if place is not None
            else MagicMock(side_effect=_default_place),
            cancel_order=MagicMock(side_effect=_cancel),
        )
        return bot, calls

    _build = _bootstrap_bot
    _NO_REFERENCE_KWARGS = {"ticker_fails": True}
    # Bootstrap has no emergency close: it ends ADOPTED_UNPROTECTED + HALT.
    _EMERGENCY_CLOSES = 0
    _FAILSAFE_STATUS = "ADOPTED_UNPROTECTED"

    def _run(self, bot):
        reconcile_bootstrap_state(bot)

    def _events(self):
        return self.bootstrap_events

    def test_adoption_stop_fits_combined_risk_budget(self):
        self._pin()
        bot, calls = self._bootstrap_bot()

        reconcile_bootstrap_state(bot)

        trade = bot.active_trades["BTC/USDT"]
        self.assertTrue(trade["adopted_orphan"])
        self.assertAlmostEqual(trade["sl"], 99.5, places=6)
        self.assertEqual(calls, [("place", 99.5)])
        self.assertEqual(trade["sl_exchange_order_id"], "sl-new")
        self.assertEqual(trade["status"], "OPEN")
        nominal_risk = abs(trade["entry"] - trade["sl"]) * trade["amount"]
        self.assertLessEqual(nominal_risk, BUDGET_USD + 1e-9)
        self.assertFalse(bot.halt_system_active)

    def test_adoption_over_budget_halts_with_protection_retained(self):
        self._pin()
        bot, calls = self._bootstrap_bot(
            amount=100.0,
            open_orders=[_stop_order("sl-existing", "BTC/USDT", "BUY", 100.0, 99.9)],
            tick=0.1,
        )

        reconcile_bootstrap_state(bot)

        trade = bot.active_trades["BTC/USDT"]
        self.assertAlmostEqual(trade["sl"], 99.9, places=6)
        self.assertGreater(
            abs(trade["entry"] - trade["sl"]) * trade["amount"], BUDGET_USD
        )
        self.assertEqual(calls, [])
        self.assertEqual(trade["sl_exchange_order_id"], "sl-existing")
        self.assertEqual(trade["status"], "OPEN")
        self._assert_entry_blocked(bot)
        payloads = _budget_events(self.bootstrap_events)
        self.assertEqual(len(payloads), 1)
        payload = payloads[0]
        self.assertEqual(payload["symbol"], "BTC/USDT")
        self.assertAlmostEqual(payload["required_stop"], 99.95, places=6)
        self.assertAlmostEqual(payload["achievable_stop"], 99.9, places=6)
        self.assertAlmostEqual(payload["budget_usd"], BUDGET_USD, places=6)
        self.assertTrue(payload["protection_verified"])

    def test_unverifiable_protection_keeps_emergency_failsafe(self):
        self._pin()
        bot, _calls = self._bootstrap_bot(place=MagicMock(return_value=None))

        reconcile_bootstrap_state(bot)

        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(trade["status"], "ADOPTED_UNPROTECTED")
        self.assertNotIn("sl_exchange_order_id", trade)
        self._assert_entry_blocked(bot)
        names = [name for name, _payload in _events(self.bootstrap_events)]
        self.assertIn("ORPHAN_HARD_SL_ATTACH_FAILED_HALT", names)
        self.assertEqual(_budget_events(self.bootstrap_events), [])

    def test_existing_stronger_stop_is_not_replaced(self):
        self._pin()
        bot, calls = self._bootstrap_bot(
            open_orders=[_stop_order("sl-tighter", "BTC/USDT", "BUY", 10.0, 99.55)]
        )

        reconcile_bootstrap_state(bot)

        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(calls, [])
        self.assertEqual(trade["sl_exchange_order_id"], "sl-tighter")
        bot.execution.cancel_order.assert_not_called()
        self.assertFalse(bot.halt_system_active)

    def test_replacement_validated_before_superseded_cancel(self):
        self._pin()
        bot, calls = self._bootstrap_bot(
            open_orders=[_stop_order("sl-stale", "BTC/USDT", "BUY", 10.0, 96.0)]
        )

        reconcile_bootstrap_state(bot)

        self.assertEqual(calls, [("place", 99.5), ("cancel", "sl-stale")])
        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(trade["sl_exchange_order_id"], "sl-new")
        self.assertEqual(trade["status"], "OPEN")

    def test_external_tighter_stop_with_client_order_id_is_retained(self):
        self._pin()
        bot, calls = self._bootstrap_bot(
            open_orders=[
                _stop_order(
                    "sl-manual",
                    "BTC/USDT",
                    "BUY",
                    10.0,
                    99.55,
                    client_order_id="MANUAL-STOP-1",
                )
            ]
        )

        reconcile_bootstrap_state(bot)

        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(calls, [])
        bot.execution.place_hard_sl.assert_not_called()
        bot.execution.cancel_order.assert_not_called()
        self.assertEqual(trade["sl_exchange_order_id"], "sl-manual")
        self.assertEqual(trade["sl_client_order_id"], "MANUAL-STOP-1")
        self.assertEqual(trade["status"], "OPEN")
        self.assertFalse(bot.halt_system_active)

    def test_percentage_fallback_stop_kept_when_tighter_than_budget(self):
        # Without a ticker the legacy percentage candidate is still computed and
        # remains the preferred (tighter) stop when the budget stop is looser.
        self._pin()
        patcher = patch.object(OperationalConfig, "ORPHAN_SL_PERCENTAGE", 0.01)
        patcher.start()
        self.addCleanup(patcher.stop)
        bot, calls = self._bootstrap_bot(amount=2.0)
        bot.execution.fetch_ticker = MagicMock(side_effect=RuntimeError("API error"))

        reconcile_bootstrap_state(bot)

        trade = bot.active_trades["BTC/USDT"]
        # Budget stop = 100 - 5/2 = 97.5; the 1% fallback (99.0) is tighter.
        self.assertAlmostEqual(trade["sl"], 99.0, places=6)
        self.assertEqual(calls, [("place", 99.0)])
        self.assertEqual(trade["sl_exchange_order_id"], "sl-new")

    def test_looser_legacy_stop_cannot_exceed_budget(self):
        # The 2% fallback (98.0) is looser than the budget stop (99.8): the
        # budget caps the adopted risk instead of following the legacy value.
        self._pin()
        patcher = patch.object(OperationalConfig, "ORPHAN_SL_PERCENTAGE", 0.02)
        patcher.start()
        self.addCleanup(patcher.stop)
        bot, calls = self._bootstrap_bot()
        bot.execution.fetch_ticker = MagicMock(side_effect=RuntimeError("API error"))
        budget_patcher = patch.object(Config, "MAX_RISK_USD", 2.0)
        budget_patcher.start()
        self.addCleanup(budget_patcher.stop)

        reconcile_bootstrap_state(bot)

        trade = bot.active_trades["BTC/USDT"]
        self.assertAlmostEqual(trade["sl"], 99.8, places=6)
        self.assertGreater(trade["sl"], 100.0 * (1 - 0.02))
        self.assertEqual(calls, [("place", 99.8)])
        self.assertAlmostEqual(
            abs(trade["entry"] - trade["sl"]) * trade["amount"], 2.0, places=9
        )

    def test_invalid_replacement_keeps_superseded_protection(self):
        self._pin()
        bot, calls = self._bootstrap_bot(
            open_orders=[_stop_order("sl-stale", "BTC/USDT", "BUY", 10.0, 96.0)],
            place=MagicMock(return_value=None),
        )

        reconcile_bootstrap_state(bot)

        self.assertEqual(calls, [])
        bot.execution.cancel_order.assert_not_called()
        trade = bot.active_trades["BTC/USDT"]
        # No replacement is credited; the verified full-size stale stop is kept.
        self.assertEqual(trade["status"], "OPEN")
        self.assertEqual(trade["sl_exchange_order_id"], "sl-stale")
        self.assertEqual(trade["sl"], 96.0)
        self._assert_entry_blocked(bot)
        self.assertEqual(len(_budget_events(self.bootstrap_events)), 1)

    def test_kept_stop_over_budget_marks_the_trade(self):
        # R4-retained-halt-flag-not-propagated (bootstrap): same rule, the
        # classification/fallback retention site judged over budget on its own
        # trigger must persist the per-trade over-budget marker.
        self._pin()
        bot, _calls = self._bootstrap_bot(
            open_orders=[_stop_order("sl-ext", "BTC/USDT", "BUY", 10.0, 96.0)],
            place=MagicMock(return_value=None),
        )

        reconcile_bootstrap_state(bot)

        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(trade["sl_exchange_order_id"], "sl-ext")
        self.assertEqual(trade["status"], "OPEN")
        self.assertTrue(trade.get("adoption_risk_budget_exceeded"))
        self._assert_entry_blocked(bot)

    def test_paper_mode_adopts_nothing(self):
        self._pin()
        bot, calls = self._bootstrap_bot()
        bot.execution.supports_real_positions = False
        with patch.object(Config, "PAPER_MODE", True):
            reconcile_bootstrap_state(bot)

        bot.execution.fetch_positions.assert_not_called()
        self.assertEqual(bot.active_trades, {})
        self.assertEqual(calls, [])
        self.assertFalse(bot.halt_system_active)


class PlanAdoptionStopBoundaryTest(_BudgetTestBase):
    """Budget/tick boundary of the shared adoption plan (no bot involved)."""

    def test_at_budget_is_not_over_budget_and_one_tick_over_is(self):
        self._pin()
        at_budget = plan_adoption_stop(
            entry=100.0,
            amount=500.0,
            side="BUY",
            balance=BALANCE,
            risk_fraction=RISK_FRACTION,
            price_tick=0.01,
        )
        self.assertFalse(at_budget["over_budget"])
        self.assertAlmostEqual(at_budget["budget_distance"], 0.01, places=12)
        self.assertAlmostEqual(at_budget["target_stop"], 99.99, places=12)
        self.assertAlmostEqual(at_budget["nominal_risk_usd"], BUDGET_USD, places=12)

        one_tick_over = plan_adoption_stop(
            entry=100.0,
            amount=501.0,
            side="BUY",
            balance=BALANCE,
            risk_fraction=RISK_FRACTION,
            price_tick=0.01,
        )
        self.assertTrue(one_tick_over["over_budget"])
        self.assertAlmostEqual(one_tick_over["target_stop"], 99.99, places=12)
        self.assertAlmostEqual(one_tick_over["achievable_stop"], 99.99, places=12)
        self.assertGreater(one_tick_over["nominal_risk_usd"], BUDGET_USD)

    def _plan(self, **overrides):
        kwargs = dict(
            entry=100.0,
            amount=10.0,
            side="BUY",
            balance=BALANCE,
            risk_fraction=RISK_FRACTION,
            price_tick=0.01,
        )
        kwargs.update(overrides)
        return plan_adoption_stop(**kwargs)

    def test_target_is_never_nonpositive(self):
        self._pin()
        with patch.object(Config, "MAX_RISK_USD", 20.0):
            plan = self._plan(amount=0.1, balance=4000.0, reference_price=100.0)
        # Raw budget stop is entry - 20 / 0.1 = -100; bounded to the pre-T2 95.
        self.assertAlmostEqual(plan["target_stop"], 95.0, places=9)
        self.assertGreater(plan["required_stop"], 0.0)
        self.assertFalse(plan["over_budget"])

    def test_crossed_budget_target_is_over_budget_for_both_sides(self):
        self._pin()
        for side, reference, crossed in (
            ("BUY", 99.0, True),
            ("BUY", 99.5, True),  # the stop would equal the trigger reference
            ("BUY", 99.6, False),
            ("SELL", 101.0, True),
            ("SELL", 100.5, True),
            ("SELL", 100.4, False),
        ):
            with self.subTest(side=side, reference=reference):
                plan = self._plan(side=side, reference_price=reference)
                self.assertIs(plan["crossed"], crossed)
                self.assertIs(plan["over_budget"], crossed)

    def test_unknown_reference_is_never_reported_as_not_crossed(self):
        self._pin()
        for reference in (None, 0.0, -1.0, float("nan"), "bad", True):
            with self.subTest(reference=reference):
                plan = self._plan(reference_price=reference)
                self.assertIsNone(plan["crossed"])
                self.assertAlmostEqual(plan["target_stop"], 99.5, places=9)

    def test_target_is_on_the_tick_grid_and_inside_the_budget(self):
        self._pin()
        plan = self._plan(
            entry=100.005, amount=100.0, balance=100.0, reference_price=101.0
        )
        self.assertAlmostEqual(plan["target_stop"], 100.0, places=9)
        self.assertFalse(plan["over_budget"])
        self.assertAlmostEqual(plan["nominal_risk_usd"], 0.5, places=9)
        plan = self._plan(
            entry=100.0, amount=10.0, price_tick=0.1, reference_price=101.0
        )
        self.assertAlmostEqual(plan["target_stop"], 99.5, places=9)
        plan = self._plan(
            entry=100.0, amount=10.07, price_tick=0.1, reference_price=101.0
        )
        # 100 - 5 / 10.07 = 99.5035: the next grid price at or above it.
        self.assertAlmostEqual(plan["target_stop"], 99.6, places=9)
        self.assertLessEqual(plan["nominal_risk_usd"], BUDGET_USD + 1e-9)


class WalletTriggerReferenceTest(_BudgetTestBase):
    """T6/R1-markprice-not-exchange-trigger-reference.

    A STOP_MARKET triggers on the last traded price, so the wallet's crossing
    check must use that same reference: the live ticker close when it is fresh,
    else the mark price already present in the position payload.
    """

    _wallet_bot = WalletAdoptionRiskBudgetTest._wallet_bot

    def _run(self, bot):
        with patch(
            "core.bot_wallet_sync.plan_adoption_stop", wraps=plan_adoption_stop
        ) as spy:
            sync_wallet(bot)
        return spy

    def test_trigger_reference_prefers_the_live_last_price(self):
        self._pin()
        bot, _calls = self._wallet_bot(mark=100.0)
        bot.price_lock = RLock()
        bot.live_prices = {"BTCUSDT": 101.0}
        bot.live_prices_ts = {"BTCUSDT": monotonic_now()}

        spy = self._run(bot)

        self.assertEqual(spy.call_args.kwargs["reference_price"], 101.0)

    def test_stale_or_missing_live_price_falls_back_to_the_mark(self):
        for label, ts in (("stale", monotonic_now() - 120.0), ("absent", None)):
            with self.subTest(label):
                self._pin()
                bot, _calls = self._wallet_bot(mark=100.0)
                bot.price_lock = RLock()
                bot.live_prices = {} if ts is None else {"BTCUSDT": 101.0}
                bot.live_prices_ts = {} if ts is None else {"BTCUSDT": ts}

                spy = self._run(bot)

                self.assertEqual(spy.call_args.kwargs["reference_price"], 100.0)


if __name__ == "__main__":
    unittest.main()
