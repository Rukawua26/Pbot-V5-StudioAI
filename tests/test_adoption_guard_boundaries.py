"""Section-D adoption guard: never skip legitimate work, stop at every boundary."""

import unittest
from threading import RLock
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from config import Config
from core.bot_wallet_sync import (
    _adoption_boundary_open,
    classify_adoption_stops,
    sync_wallet,
)
from core.config.operational import OperationalConfig

POS = [
    {
        "symbol": "BTC/USDT:USDT",
        "contracts": 10.0,
        "side": "long",
        "entryPrice": 100.0,
        "unrealizedPnl": 0.0,
        "info": {},
    }
]
BOUNDARIES = [
    "entre C y D",
    "antes de leer los stops previos",
    "durante la lectura de los stops previos",
    "antes de buscar el SL de reemplazo",
    "antes de colocar el HARD SL",
    "tras colocar el HARD SL",
    "antes de cancelar los stops superseded",
]


def _stop(oid, trigger, amount=10.0):
    return {
        "id": oid,
        "symbol": "BTC/USDT",
        "type": "STOP_MARKET",
        "side": "SELL",
        "reduceOnly": True,
        "amount": amount,
        "stopPrice": trigger,
    }


class _Tracker:
    """Records held locks, lock-order violations and the lock set at each save."""

    def __init__(self):
        self.held, self.violations, self.saves_held = [], [], []

    def lock(self, name):
        tracker = self
        inner = RLock()

        class _L:
            def __enter__(self):
                if name == "lock" and "db_lock" in tracker.held:
                    tracker.violations.append("bot.lock acquired under bot.db_lock")
                inner.acquire()
                tracker.held.append(name)

            def __exit__(self, *_exc):
                tracker.held.remove(name)
                inner.release()

        return _L()

    def network(self, name, fn):
        def _call(*args, **kwargs):
            if self.held:
                self.violations.append(f"{name} called holding {self.held}")
            return fn(*args, **kwargs)

        return _call


class AdoptionGuardBoundaryTest(unittest.TestCase):
    def setUp(self):
        self._pin()

    def _pin(self):
        for target, attr, value in (
            (Config, "MAX_RISK_USD", 5.0),
            (Config, "RISK_PER_TRADE_PCT", 0.005),
            (Config, "PAPER_MODE", False),
            (OperationalConfig, "ORPHAN_ADOPTION_MIN_SIZE_USD", 10.0),
            (OperationalConfig, "ORPHAN_ADOPTION_MAX_SIZE_USD", 100000.0),
        ):
            p = patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        for name in ("append_execution_event", "send_telegram_msg"):
            p = patch(f"core.bot_wallet_sync.{name}")
            p.start()
            self.addCleanup(p.stop)

    def _bot(self, open_orders=(), close_after_place=False):
        calls = []

        def _save(key, state):
            calls.append(("save", key))
            return True

        def _place(symbol, side, qty, price, **_kw):
            calls.append(("place", round(float(price), 6)))
            if close_after_place:
                self._close()
            return {
                "id": "sl-new",
                "symbol": symbol,
                "type": "STOP_MARKET",
                "side": "sell",
                "amount": qty,
                "status": "open",
                "info": {"reduceOnly": True},
                "stopPrice": price,
            }

        bot = SimpleNamespace(
            lock=RLock(),
            db_lock=RLock(),
            balance_lock=RLock(),
            active_trades={},
            balance=1000.0,
            is_paused=False,
            integrity_lock_active=False,
            halt_system_active=False,
            get_current_balance=lambda: 1000.0,
            log=MagicMock(),
        )
        bot.brain = SimpleNamespace(
            save_active_trade_state=MagicMock(side_effect=_save),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(
                side_effect=lambda key: calls.append(("delete", key))
            ),
        )
        bot.execution = SimpleNamespace(
            exchange=SimpleNamespace(
                markets={
                    "BTC/USDT": {
                        "info": {
                            "filters": [
                                {"filterType": "PRICE_FILTER", "tickSize": "0.01"}
                            ]
                        }
                    }
                }
            ),
            fetch_positions=lambda: POS,
            fetch_open_orders=lambda _s=None: list(open_orders),
            place_hard_sl=MagicMock(side_effect=_place),
            cancel_order=MagicMock(
                side_effect=lambda _s, oid: calls.append(("cancel", oid))
            ),
            last_hard_sl_error="",
        )
        self.bot = bot
        return bot, calls

    def _close(self):
        self.bot.active_trades.pop("BTC/USDT", None)
        self.bot.brain.delete_active_trade_state("BTC/USDT")

    def test_happy_path_places_saves_and_revalidates_every_boundary(self):
        bot, calls = self._bot()
        seen = []
        real = _adoption_boundary_open

        def _record(b, key, symbol, trade, boundary):
            v = real(b, key, symbol, trade, boundary)
            seen.append((boundary, v))
            return v

        with patch("core.bot_wallet_sync._adoption_boundary_open", side_effect=_record):
            sync_wallet(bot)
        t = bot.active_trades["BTC/USDT"]
        self.assertEqual(
            calls, [("save", "BTC/USDT"), ("place", 99.5), ("save", "BTC/USDT")]
        )
        self.assertEqual([n for n, _ in seen], BOUNDARIES)
        self.assertTrue(all(v for _, v in seen))
        self.assertEqual(t["sl_exchange_order_id"], "sl-new")
        self.assertEqual(t["status"], "OPEN")
        self.assertFalse(bot.halt_system_active)

    def test_retained_stop_is_adopted_without_place_or_cancel(self):
        bot, calls = self._bot(open_orders=[_stop("sl-ext", 99.55)])
        sync_wallet(bot)
        self.assertEqual(calls, [("save", "BTC/USDT"), ("save", "BTC/USDT")])
        bot.execution.place_hard_sl.assert_not_called()
        bot.execution.cancel_order.assert_not_called()
        self.assertEqual(
            bot.active_trades["BTC/USDT"]["sl_exchange_order_id"], "sl-ext"
        )

    def test_superseded_stops_cancelled_only_after_validated_place(self):
        bot, calls = self._bot(
            open_orders=[
                _stop("weak-a", 96.0),
                _stop("weak-b", 95.0),
                _stop("weak-c", 94.0),
            ]
        )
        sync_wallet(bot)
        self.assertEqual(calls[2], ("place", 99.5))
        self.assertEqual(calls[3], ("save", "BTC/USDT"))
        self.assertEqual(
            sorted(c[1] for c in calls[4:]), ["weak-a", "weak-b", "weak-c"]
        )

    def test_close_after_place_leaves_no_resurrected_row(self):
        bot, calls = self._bot(
            open_orders=[_stop("weak", 96.0)], close_after_place=True
        )
        sync_wallet(bot)
        at = [i for i, c in enumerate(calls) if c[0] == "place"]
        self.assertEqual(at, [2])
        self.assertEqual(
            [c for c in calls[at[0] + 1 :] if c[0] in ("save", "cancel")], []
        )
        self.assertNotIn("BTC/USDT", bot.active_trades)
        self.assertFalse(bot.is_paused)
        self.assertFalse(bot.halt_system_active)

    def test_close_at_each_boundary_stops_before_the_next_write(self):
        real = _adoption_boundary_open
        expected = {
            "entre C y D": [("save", "BTC/USDT"), ("delete", "BTC/USDT")],
            "antes de leer los stops previos": [
                ("save", "BTC/USDT"),
                ("delete", "BTC/USDT"),
            ],
            "durante la lectura de los stops previos": [
                ("save", "BTC/USDT"),
                ("delete", "BTC/USDT"),
            ],
            "antes de buscar el SL de reemplazo": [
                ("save", "BTC/USDT"),
                ("save", "BTC/USDT"),
                ("delete", "BTC/USDT"),
            ],
            "antes de colocar el HARD SL": [
                ("save", "BTC/USDT"),
                ("save", "BTC/USDT"),
                ("delete", "BTC/USDT"),
            ],
            "tras colocar el HARD SL": [
                ("save", "BTC/USDT"),
                ("save", "BTC/USDT"),
                ("place", 99.5),
                ("delete", "BTC/USDT"),
            ],
            "antes de cancelar los stops superseded": [
                ("save", "BTC/USDT"),
                ("save", "BTC/USDT"),
                ("place", 99.5),
                ("save", "BTC/USDT"),
                ("cancel", "weak"),
                ("delete", "BTC/USDT"),
            ],
        }
        for target in BOUNDARIES:
            with self.subTest(boundary=target):
                self._pin()
                bot, calls = self._bot(open_orders=[_stop("weak", 96.0)])

                def _close_at(b, key, symbol, trade, boundary, _t=target):
                    v = real(b, key, symbol, trade, boundary)
                    if boundary == _t:
                        self._close()
                        return False
                    return v

                with patch(
                    "core.bot_wallet_sync._adoption_boundary_open",
                    side_effect=_close_at,
                ):
                    sync_wallet(bot)
                self.assertEqual(calls, expected[target])
                self.assertNotIn("BTC/USDT", bot.active_trades)
                self.assertFalse(bot.halt_system_active)

    # T5a: retained-stop, repair-reservation and existing-stop saves must check
    # the live record, mutate and save inside ONE ``bot.lock`` acquisition
    # (``bot.db_lock`` nested): a close landing right after the guard returned
    # True must not resurrect the deleted row as OPEN.

    def _after_guard(self, boundary, action):
        real = _adoption_boundary_open

        def _hook(b, key, symbol, trade, name):
            value = real(b, key, symbol, trade, name)
            if name == boundary and value:
                action()
            return value

        return patch("core.bot_wallet_sync._adoption_boundary_open", side_effect=_hook)

    def _tracked(self, bot, calls):
        tr = _Tracker()
        bot.lock, bot.db_lock = tr.lock("lock"), tr.lock("db_lock")

        def _save(key, state):
            calls.append(("save", key))
            tr.saves_held.append(list(tr.held))
            return True

        bot.brain.save_active_trade_state = MagicMock(side_effect=_save)
        ex = bot.execution
        for name in ("fetch_open_orders", "place_hard_sl", "cancel_order"):
            setattr(ex, name, tr.network(name, getattr(ex, name)))
        return tr

    def _book_with_replacement(self, bot):
        def _book(_s=None):
            pending = (bot.active_trades.get("BTC/USDT") or {}).get(
                "sl_repair_pending_client_order_id"
            )
            orders = [_stop("weak", 96.0)]
            if pending:
                orders.append({**_stop("sl-repl", 99.5), "clientOrderId": pending})
            return orders

        bot.execution.fetch_open_orders = _book

    def test_close_after_guard_does_not_resurrect_retained_stop(self):
        bot, calls = self._bot(open_orders=[_stop("sl-ext", 99.55)])
        with self._after_guard("antes de guardar el SL externo retenido", self._close):
            sync_wallet(bot)
        self.assertEqual(calls, [("save", "BTC/USDT"), ("delete", "BTC/USDT")])
        self.assertNotIn("BTC/USDT", bot.active_trades)
        bot.execution.place_hard_sl.assert_not_called()
        bot.execution.cancel_order.assert_not_called()

    def test_retained_stop_never_overwrites_a_moved_status(self):
        for name in ("before the retained guard", "after the retained guard"):
            with self.subTest(name):
                self._pin()
                bot, calls = self._bot(open_orders=[_stop("sl-ext", 99.55)])

                def _move():
                    bot.active_trades["BTC/USDT"]["status"] = "CLOSING_INITIATED"

                if name.startswith("before"):
                    # Moved after the last section-D guard, before the adopt call.
                    real_classify = classify_adoption_stops

                    def _classify(*args, **kwargs):
                        _move()
                        return real_classify(*args, **kwargs)

                    ctx = patch(
                        "core.bot_wallet_sync.classify_adoption_stops", _classify
                    )
                else:
                    ctx = self._after_guard(
                        "antes de guardar el SL externo retenido", _move
                    )
                with ctx:
                    sync_wallet(bot)
                trade = bot.active_trades["BTC/USDT"]
                self.assertEqual(calls, [("save", "BTC/USDT")])
                self.assertEqual(trade["status"], "CLOSING_INITIATED")
                self.assertIsNone(trade["sl_exchange_order_id"])

    def test_close_after_guard_does_not_resurrect_repair_reservation(self):
        bot, calls = self._bot(open_orders=[_stop("weak", 96.0)])
        with self._after_guard(
            "antes de reservar el clientOrderId de reparación", self._close
        ):
            sync_wallet(bot)
        self.assertEqual(calls, [("save", "BTC/USDT"), ("delete", "BTC/USDT")])
        self.assertNotIn("BTC/USDT", bot.active_trades)
        bot.execution.place_hard_sl.assert_not_called()

    def test_close_after_guard_does_not_resurrect_existing_stop_branch(self):
        bot, calls = self._bot()
        self._book_with_replacement(bot)
        with self._after_guard("antes de adoptar el SL existente", self._close):
            sync_wallet(bot)
        self.assertEqual(
            calls,
            [("save", "BTC/USDT"), ("save", "BTC/USDT"), ("delete", "BTC/USDT")],
        )
        self.assertNotIn("BTC/USDT", bot.active_trades)
        bot.execution.place_hard_sl.assert_not_called()
        bot.execution.cancel_order.assert_not_called()

    def test_live_writes_share_one_ascending_lock_pair_without_network(self):
        # Retained flow: adoption save + retained save; repair flow: adoption save,
        # pending reservation and existing-stop save (then the stale cancel).
        cases = {
            "retained": ([_stop("sl-ext", 99.55)], 2, None),
            "repair": (None, 3, "sl-repl"),
        }
        for name, (orders, saves, sl_id) in cases.items():
            with self.subTest(name):
                self._pin()
                bot, calls = self._bot(open_orders=orders or ())
                tr = self._tracked(bot, calls)
                if orders is None:
                    self._book_with_replacement(bot)
                    bot.execution.fetch_open_orders = tr.network(
                        "fetch_open_orders", bot.execution.fetch_open_orders
                    )
                sync_wallet(bot)
                self.assertEqual(len(tr.saves_held), saves)
                # Every save (section C and each T5a write) holds the ascending pair.
                self.assertTrue(
                    all(h == ["lock", "db_lock"] for h in tr.saves_held),
                    tr.saves_held,
                )
                self.assertEqual(tr.violations, [])
                self.assertEqual(
                    bot.active_trades["BTC/USDT"]["sl_exchange_order_id"],
                    sl_id or "sl-ext",
                )


if __name__ == "__main__":
    unittest.main()
