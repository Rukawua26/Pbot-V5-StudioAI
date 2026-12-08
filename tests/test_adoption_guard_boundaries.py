"""Section-D adoption guard: never skip legitimate work, stop at every boundary."""

import unittest
from threading import RLock
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from config import Config
from core.bot_wallet_sync import (
    _adopt_trade_protection,
    _adoption_boundary_open,
    _ensure_hard_sl_attached,
    _find_verified_hard_sl_order,
    _hard_sl_order_covers_trade,
    _provable_orphan_client_id,
    _reconcile_orphan_stop_after_close,
    _trigger_reference_price,
    classify_adoption_stops,
    sync_wallet,
)
from core.execution_safety import (
    hard_sl_protective_order,
    hard_sl_trigger_adequate,
    sl_side_for_trade_side,
)
from core.reconciliation import most_protective_verified_stop
from core.config.operational import OperationalConfig
from core.time_utils import monotonic_now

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
        # T5c: the known superseded stop is recorded through the guarded
        # persist (one extra save) before the replacement is placed.
        self.assertEqual(calls[3], ("place", 99.5))
        self.assertEqual(calls[4], ("save", "BTC/USDT"))
        self.assertEqual(
            sorted(c[1] for c in calls[5:]), ["weak-a", "weak-b", "weak-c"]
        )

    def test_close_after_place_leaves_no_resurrected_row(self):
        bot, calls = self._bot(
            open_orders=[_stop("weak", 96.0)], close_after_place=True
        )
        sync_wallet(bot)
        at = [i for i, c in enumerate(calls) if c[0] == "place"]
        self.assertEqual(at, [3])
        self.assertEqual(
            [c for c in calls[at[0] + 1 :] if c[0] in ("save", "cancel")], []
        )
        self.assertNotIn("BTC/USDT", bot.active_trades)
        # T5c: the in-flight stop must not stay unowned; this fixture's close
        # leaves the exchange position open, so reconciliation is ambiguous
        # and fails closed (HALT + manual record, never a blind cancel).
        self.assertTrue(bot.is_paused)
        self.assertTrue(bot.halt_system_active)
        reasons = [
            call.args[2].get("reason")
            for call in bot.brain.save_error_snapshot.call_args_list
        ]
        self.assertIn("ORPHAN_INFLIGHT_STOP_EXPOSURE_STILL_OPEN", reasons)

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
                ("save", "BTC/USDT"),
                ("delete", "BTC/USDT"),
            ],
            "antes de colocar el HARD SL": [
                ("save", "BTC/USDT"),
                ("save", "BTC/USDT"),
                ("save", "BTC/USDT"),
                ("delete", "BTC/USDT"),
            ],
            "tras colocar el HARD SL": [
                ("save", "BTC/USDT"),
                ("save", "BTC/USDT"),
                ("save", "BTC/USDT"),
                ("place", 99.5),
                ("delete", "BTC/USDT"),
            ],
            "antes de cancelar los stops superseded": [
                ("save", "BTC/USDT"),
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
                if target == "tras colocar el HARD SL":
                    # T5c: a stop accepted in flight must not stay unowned;
                    # the fixture keeps the exchange position open, so the
                    # orphan reconciliation fails closed instead of cancelling.
                    self.assertTrue(bot.halt_system_active)
                else:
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

    def test_owned_stop_id_is_only_recorded_inside_the_window_guard(self):
        # R1-owned-stop-id-mutation-outside-guard: the superseded stop id used
        # to be written on the captured record outside any guard; a status
        # moved by a close must leave the live record untouched.
        bot, calls = self._bot(open_orders=[_stop("weak", 96.0)])

        def _move():
            bot.active_trades["BTC/USDT"]["status"] = "CLOSING_INITIATED"

        real_classify = classify_adoption_stops

        def _classify(*args, **kwargs):
            result = real_classify(*args, **kwargs)
            _move()
            return result

        with patch("core.bot_wallet_sync.classify_adoption_stops", _classify):
            sync_wallet(bot)
        trade = bot.active_trades["BTC/USDT"]
        self.assertEqual(calls, [("save", "BTC/USDT")])
        self.assertEqual(trade["status"], "CLOSING_INITIATED")
        self.assertIsNone(trade.get("sl_exchange_order_id"))
        bot.execution.place_hard_sl.assert_not_called()
        bot.execution.cancel_order.assert_not_called()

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
        self.assertEqual(
            calls,
            [("save", "BTC/USDT"), ("save", "BTC/USDT"), ("delete", "BTC/USDT")],
        )
        self.assertNotIn("BTC/USDT", bot.active_trades)
        bot.execution.place_hard_sl.assert_not_called()

    def test_close_after_guard_does_not_resurrect_existing_stop_branch(self):
        bot, calls = self._bot()
        self._book_with_replacement(bot)
        with self._after_guard("antes de adoptar el SL existente", self._close):
            sync_wallet(bot)
        self.assertEqual(
            calls,
            [
                ("save", "BTC/USDT"),
                ("save", "BTC/USDT"),
                ("save", "BTC/USDT"),
                ("delete", "BTC/USDT"),
            ],
        )
        self.assertNotIn("BTC/USDT", bot.active_trades)
        bot.execution.place_hard_sl.assert_not_called()
        bot.execution.cancel_order.assert_not_called()
        # T5c (R1-001): the replacement stays in the book unowned; the
        # fixture's exposure stays open, so reconciliation fails closed.
        self.assertTrue(bot.halt_system_active)

    def test_orphan_reconcile_never_cancels_without_a_coid_the_bot_sent(self):
        # Identity must come from a clientOrderId this bot sent, never from the
        # exchange order itself: otherwise a manual stop could be cancelled. With
        # no provable coid the reconcile must fail closed.
        bot, calls = self._bot()
        bot.execution.fetch_positions = lambda: []
        bot.execution.fetch_order_by_client_id = MagicMock(
            return_value={
                "id": "sl-user",
                "clientOrderId": "user-coid-1",
                "status": "open",
                "amount": 10.0,
                "stopPrice": 99.9,
            }
        )
        _reconcile_orphan_stop_after_close(
            bot, "BTC/USDT", _stop("sl-user", 99.9), "", "el SL existente"
        )
        bot.execution.cancel_order.assert_not_called()
        bot.execution.fetch_order_by_client_id.assert_not_called()
        self.assertTrue(bot.halt_system_active)
        snapshots = str(bot.brain.save_error_snapshot.call_args_list)
        self.assertIn("ORPHAN_INFLIGHT_STOP_IDENTITY_UNVERIFIED", snapshots)

    def test_live_writes_share_one_ascending_lock_pair_without_network(self):
        # Retained flow: adoption save + retained save; repair flow: adoption save,
        # pending reservation and existing-stop save (then the stale cancel).
        cases = {
            "retained": ([_stop("sl-ext", 99.55)], 2, None),
            # T5c: section C + owned-stop persist + reservation + existing stop.
            "repair": (None, 4, "sl-repl"),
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

    # T5c (R3-orphan-inflight-stop): a close that completes while the
    # replacement is in flight cancels only the orders it knows; a stop the
    # exchange accepted afterwards survives unowned. Reconcile the EXACT
    # returned identity (exposure first, then fetch by the clientOrderId this
    # bot sent, cancel only that order), else HALT for manual reconciliation.

    def test_reservation_and_existing_stop_never_overwrite_a_moved_status(self):
        # R3-require-open-sites-unpinned: both sites persist only for the
        # still-OPEN captured record, in both directions (status moved before
        # the boundary guard, and after it, inside the persist's own check).
        # R2-001/R3-skip-log-conflates-causes: the skip log names the observed
        # cause instead of always saying the trade was closed.
        for site, boundary in (
            ("reservation", "antes de reservar el clientOrderId de reparación"),
            ("existing_stop", "antes de adoptar el SL existente"),
        ):
            for direction in ("before the guard", "after the guard"):
                with self.subTest(site=site, direction=direction):
                    self._pin()
                    bot, calls = self._bot(open_orders=[_stop("weak", 96.0)])
                    if site == "existing_stop":
                        self._book_with_replacement(bot)

                    def _move():
                        bot.active_trades["BTC/USDT"]["status"] = "CLOSING_INITIATED"

                    if direction.startswith("before"):
                        real_classify = classify_adoption_stops

                        def _classify(*args, **kwargs):
                            result = real_classify(*args, **kwargs)
                            _move()
                            return result

                        ctx = patch(
                            "core.bot_wallet_sync.classify_adoption_stops", _classify
                        )
                    else:
                        ctx = self._after_guard(boundary, _move)
                    with ctx:
                        sync_wallet(bot)
                    trade = bot.active_trades["BTC/USDT"]
                    self.assertEqual(trade["status"], "CLOSING_INITIATED")
                    bot.execution.place_hard_sl.assert_not_called()
                    messages = [
                        str(call.args[0])
                        for call in bot.log.call_args_list
                        if call.args
                    ]
                    if direction.startswith("before"):
                        # The owned-stop persist itself skips: one save only.
                        self.assertEqual(calls, [("save", "BTC/USDT")])
                        self.assertIsNone(trade.get("sl_exchange_order_id"))
                        self.assertFalse(bot.halt_system_active)
                    elif site == "reservation":
                        self.assertEqual(
                            calls,
                            [("save", "BTC/USDT"), ("save", "BTC/USDT")],
                        )
                        self.assertFalse(bot.halt_system_active)
                        self.assertTrue(
                            any(
                                "estado ya no es OPEN" in m and "CLOSING_INITIATED" in m
                                for m in messages
                            ),
                            messages,
                        )
                    else:
                        # The existing stop is left unowned: reconciliation
                        # finds the fixture's exposure still open and halts.
                        self.assertEqual(
                            calls,
                            [
                                ("save", "BTC/USDT"),
                                ("save", "BTC/USDT"),
                                ("save", "BTC/USDT"),
                            ],
                        )
                        bot.execution.cancel_order.assert_not_called()
                        self.assertTrue(bot.halt_system_active)
                        self.assertTrue(
                            any(
                                "estado ya no es OPEN" in m and "CLOSING_INITIATED" in m
                                for m in messages
                            ),
                            messages,
                        )

    def _closed_wallet(self, bot, flat_after_close):
        state = {"closed": False}

        def _positions():
            return [] if flat_after_close and state["closed"] else POS

        def _close():
            state["closed"] = True
            self._close()

        bot.execution.fetch_positions = _positions
        return _close

    def _fetch_by_coid_bot(self, bot):
        fetched = []

        def _fetch(symbol, coid):
            fetched.append(str(coid))
            return {
                "id": "sl-new",
                "symbol": symbol,
                "type": "STOP_MARKET",
                "side": "SELL",
                "reduceOnly": True,
                "amount": 10.0,
                "stopPrice": 99.5,
                "clientOrderId": coid,
                "status": "open",
            }

        bot.execution.fetch_order_by_client_id = MagicMock(side_effect=_fetch)
        return fetched

    def _close_at_placement_boundary(self, close):
        real = _adoption_boundary_open

        def _hook(b, key, symbol, trade, boundary):
            value = real(b, key, symbol, trade, boundary)
            if boundary == "tras colocar el HARD SL":
                close()
                return False
            return value

        return patch("core.bot_wallet_sync._adoption_boundary_open", side_effect=_hook)

    def test_close_during_placement_cancels_the_exact_orphan_stop(self):
        bot, calls = self._bot(open_orders=[_stop("weak", 96.0)])
        close = self._closed_wallet(bot, flat_after_close=True)
        fetched = self._fetch_by_coid_bot(bot)
        with self._close_at_placement_boundary(close):
            with patch("core.bot_wallet_sync.append_execution_event") as events:
                sync_wallet(bot)
        self.assertEqual([c for c in calls if c[0] == "place"], [("place", 99.5)])
        self.assertEqual([c for c in calls if c[0] == "cancel"], [("cancel", "sl-new")])
        self.assertEqual(len(fetched), 1)
        self.assertTrue(fetched[0])
        self.assertNotIn("BTC/USDT", bot.active_trades)
        self.assertFalse(bot.is_paused)
        names = [call.args[1] for call in events.call_args_list]
        self.assertIn("ORPHAN_INFLIGHT_STOP_CANCELLED", names)

    def test_close_during_placement_with_open_exposure_halts_without_cancel(self):
        bot, calls = self._bot(open_orders=[_stop("weak", 96.0)])
        close = self._closed_wallet(bot, flat_after_close=False)
        with self._close_at_placement_boundary(close):
            sync_wallet(bot)
        self.assertEqual([c for c in calls if c[0] == "place"], [("place", 99.5)])
        self.assertEqual([c for c in calls if c[0] == "cancel"], [])
        self.assertNotIn("BTC/USDT", bot.active_trades)
        self.assertTrue(bot.is_paused)
        self.assertTrue(bot.integrity_lock_active)
        self.assertTrue(bot.halt_system_active)
        reasons = [
            call.args[2].get("reason")
            for call in bot.brain.save_error_snapshot.call_args_list
        ]
        self.assertIn("ORPHAN_INFLIGHT_STOP_EXPOSURE_STILL_OPEN", reasons)

    def test_close_during_placement_cancel_failure_halts_for_manual_review(self):
        bot, calls = self._bot(open_orders=[_stop("weak", 96.0)])
        close = self._closed_wallet(bot, flat_after_close=True)
        fetched = self._fetch_by_coid_bot(bot)
        bot.execution.cancel_order = MagicMock(
            side_effect=RuntimeError("cancel endpoint down")
        )
        with self._close_at_placement_boundary(close):
            sync_wallet(bot)
        self.assertEqual(len(fetched), 1)
        self.assertNotIn("BTC/USDT", bot.active_trades)
        self.assertTrue(bot.is_paused)
        self.assertTrue(bot.integrity_lock_active)
        self.assertTrue(bot.halt_system_active)
        reasons = [
            call.args[2].get("reason")
            for call in bot.brain.save_error_snapshot.call_args_list
        ]
        self.assertIn("ORPHAN_INFLIGHT_STOP_CANCEL_FAILED", reasons)


class T6ReviewFollowUpTest(unittest.TestCase):
    """T6: the seven advisories of the T5c native review.

    Each one is a narrow hole in the T5c protection work: a cancel with no
    provable id, a terminal stop treated as unresolved, a reservation that
    outranks a recorded identity, an unrecorded stop after a guarded persist
    skip, and a bootstrap conflict that vanishes without a trace.
    """

    def setUp(self):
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

    def _bot(self):
        calls = []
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
            save_active_trade_state=MagicMock(return_value=True),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
        )
        bot.execution = SimpleNamespace(
            fetch_positions=lambda: [],
            fetch_open_orders=lambda _symbol=None: [],
            place_hard_sl=MagicMock(),
            cancel_order=MagicMock(
                side_effect=lambda _symbol, order_id: calls.append(("cancel", order_id))
            ),
        )
        return bot, calls

    def _reasons(self, bot):
        return [
            call.args[2].get("reason")
            for call in bot.brain.save_error_snapshot.call_args_list
        ]

    def test_orphan_reconcile_requires_a_fetched_order_id_before_cancel(self):
        # R2-001: a coid-matching reply without an id used to reach
        # cancel(symbol, ""), which targets nothing and hides the ambiguity.
        bot, calls = self._bot()
        bot.execution.fetch_order_by_client_id = MagicMock(
            return_value={"clientOrderId": "BOT-1", "status": "open"}
        )

        _reconcile_orphan_stop_after_close(
            bot, "BTC/USDT", {"clientOrderId": "BOT-1"}, "BOT-1", "el SL existente"
        )

        self.assertEqual(calls, [])
        self.assertTrue(bot.halt_system_active)
        self.assertIn("ORPHAN_INFLIGHT_STOP_IDENTITY_UNVERIFIED", self._reasons(bot))

    def test_terminal_verified_orphan_is_resolved_without_halting(self):
        # R3-orphan-terminal-status-halt/R4-001: a stop already canceled or
        # expired is resolved, not an unresolvable identity.
        bot, calls = self._bot()
        bot.execution.fetch_order_by_client_id = MagicMock(
            return_value={
                "id": "sl-1",
                "clientOrderId": "BOT-1",
                "status": "canceled",
            }
        )

        with patch("core.bot_wallet_sync.append_execution_event") as events:
            _reconcile_orphan_stop_after_close(
                bot,
                "BTC/USDT",
                {"id": "sl-1", "clientOrderId": "BOT-1"},
                "BOT-1",
                "el SL existente",
            )

        self.assertEqual(calls, [])
        self.assertFalse(bot.is_paused)
        self.assertFalse(bot.integrity_lock_active)
        self.assertFalse(bot.halt_system_active)
        self.assertEqual(self._reasons(bot), [])
        names = [call.args[1] for call in events.call_args_list]
        self.assertIn("ORPHAN_INFLIGHT_STOP_ALREADY_TERMINAL", names)

    def test_provable_coid_prefers_the_recorded_identity(self):
        # R1-own-coid-invariant + R1/R3-coid-precedence: the recorded coid is
        # provable when the recorded exchange id is that exact order, and it
        # outranks a reservation that may never have reached the exchange. The
        # exchange order's own coid is never usable provenance.
        recorded = {
            "sl_exchange_order_id": "sl-1",
            "sl_client_order_id": "BOT-RECORDED",
            "sl_repair_pending_client_order_id": "BOT-PENDING",
        }
        self.assertEqual(
            _provable_orphan_client_id(recorded, {"id": "sl-1"}), "BOT-RECORDED"
        )
        self.assertEqual(
            _provable_orphan_client_id(recorded, {"id": "sl-other"}), "BOT-PENDING"
        )
        self.assertEqual(
            _provable_orphan_client_id(
                {"sl_repair_pending_client_order_id": "BOT-PENDING"},
                {"id": "sl-1", "clientOrderId": "USER-COID"},
            ),
            "BOT-PENDING",
        )
        self.assertEqual(
            _provable_orphan_client_id({}, {"id": "sl-1", "clientOrderId": "USER"}),
            "",
        )

    def test_owned_stop_persist_skip_reconciles_the_exact_identity(self):
        # R4-002: the guarded owned-stop persist was the only skip site that
        # left a superseded stop in the book unowned and unrecorded.
        bot, calls = self._bot()
        trade = {
            "trade_key": "BTC/USDT",
            "symbol": "BTC/USDT",
            "side": "BUY",
            "entry": 100.0,
            "amount": 10.0,
            "sl": 99.5,
            "status": "OPEN",
            "sl_exchange_order_id": "sl-owned",
            "sl_client_order_id": "BOT-RECORDED",
        }
        bot.active_trades["BTC/USDT"] = trade
        owned = {
            "id": "sl-owned",
            "type": "STOP_MARKET",
            "side": "sell",
            "reduceOnly": True,
            "amount": 10.0,
            "stopPrice": 96.0,
            "clientOrderId": "BOT-RECORDED",
        }
        bot.execution.fetch_order_by_client_id = MagicMock(
            return_value={**owned, "status": "open"}
        )
        info = {"symbol": "BTC/USDT", "side": "BUY", "entry": 100.0, "amount": 10.0}

        def _classify(*_args, **_kwargs):
            # The close lands while the book is read: the guarded persist skips.
            bot.active_trades.pop("BTC/USDT", None)
            return [], [owned]

        with patch("core.bot_wallet_sync._classify_adopted_stops", _classify):
            _adopt_trade_protection(
                bot, "BTC/USDT", "BTC/USDT", trade, info, plan=object()
            )

        bot.execution.fetch_order_by_client_id.assert_called_once_with(
            "BTC/USDT", "BOT-RECORDED"
        )
        self.assertEqual(calls, [("cancel", "sl-owned")])
        self.assertFalse(bot.halt_system_active)

    def test_owned_stop_without_provenance_is_reported_not_cancelled(self):
        # R4-002, the other half: an external stop the bot never sent has no
        # provenance to cancel by, so it keeps protecting the exposure and the
        # skip is reported instead of halting on an unverifiable identity.
        bot, calls = self._bot()
        trade = {
            "trade_key": "BTC/USDT",
            "symbol": "BTC/USDT",
            "side": "BUY",
            "entry": 100.0,
            "amount": 10.0,
            "sl": 99.5,
            "status": "OPEN",
            "sl_exchange_order_id": "sl-other",
            "sl_client_order_id": "BOT-RECORDED",
        }
        bot.active_trades["BTC/USDT"] = trade
        external = {
            "id": "sl-manual",
            "type": "STOP_MARKET",
            "side": "sell",
            "reduceOnly": True,
            "amount": 10.0,
            "stopPrice": 96.0,
            "clientOrderId": "USER-COID",
        }
        bot.execution.fetch_positions = lambda: [POS[0]]
        bot.execution.fetch_order_by_client_id = MagicMock()
        info = {"symbol": "BTC/USDT", "side": "BUY", "entry": 100.0, "amount": 10.0}

        def _classify(*_args, **_kwargs):
            bot.active_trades.pop("BTC/USDT", None)
            return [], [external]

        with patch("core.bot_wallet_sync._classify_adopted_stops", _classify):
            _adopt_trade_protection(
                bot, "BTC/USDT", "BTC/USDT", trade, info, plan=object()
            )

        bot.execution.fetch_order_by_client_id.assert_not_called()
        self.assertEqual(calls, [])
        self.assertFalse(bot.halt_system_active)
        self.assertEqual(self._reasons(bot), [])
        messages = [str(call.args[0]) for call in bot.log.call_args_list if call.args]
        self.assertTrue(
            any("protección parcial" in message for message in messages), messages
        )

    def test_existing_stop_skip_reconciles_only_a_provable_identity(self):
        # The existing-stop skip site (the one T5c verification blocked on):
        # an exchange order that carries a coid the bot knows is STILL not
        # provable provenance, because the recorded exchange id names a
        # different order. Reverting this site to its T5b shape
        # (`_order_client_id(existing_sl) or pending_coid`) would cancel by the
        # exchange's own coid instead of failing closed here.
        bot, calls = self._bot()
        bot.execution.exchange = SimpleNamespace(
            markets={
                "BTC/USDT": {
                    "info": {
                        "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}]
                    }
                }
            }
        )
        trade = {
            "trade_key": "BTC/USDT",
            "symbol": "BTC/USDT",
            "side": "BUY",
            "entry": 100.0,
            "amount": 10.0,
            "sl": 99.5,
            "status": "OPEN",
            "sl_exchange_order_id": "sl-old",
            "sl_client_order_id": "BOT-RECORDED",
        }
        # A different record owns the key, so the guarded persist skips.
        bot.active_trades["BTC/USDT"] = {
            "trade_key": "BTC/USDT",
            "status": "CLOSING_INITIATED",
        }
        replacement = {
            "id": "sl-replacement",
            "symbol": "BTC/USDT",
            "type": "STOP_MARKET",
            "side": "sell",
            "reduceOnly": True,
            "amount": 10.0,
            "stopPrice": 99.5,
            "clientOrderId": "BOT-RECORDED",
        }
        bot.execution.fetch_open_orders = lambda _symbol=None: [dict(replacement)]
        bot.execution.fetch_order_by_client_id = MagicMock(
            return_value={**replacement, "status": "open"}
        )
        info = {"symbol": "BTC/USDT", "side": "BUY", "entry": 100.0, "amount": 10.0}

        _ensure_hard_sl_attached(bot, "BTC/USDT", trade, info, trade_key="BTC/USDT")

        bot.execution.fetch_order_by_client_id.assert_not_called()
        self.assertEqual(calls, [])
        self.assertTrue(bot.halt_system_active)
        self.assertIn("ORPHAN_INFLIGHT_STOP_IDENTITY_UNVERIFIED", self._reasons(bot))

    def _price_bot(self, prices=None, stamps=None):
        bot, _calls = self._bot()
        bot.price_lock = RLock()
        bot.live_prices = dict(prices or {})
        bot.live_prices_ts = dict(stamps or {})
        return bot

    def _logged_messages(self, bot):
        return [str(call.args[0]) for call in bot.log.call_args_list if call.args]

    def test_ticker_reference_uses_only_same_instrument_key_forms(self):
        # T9/R1-crossmarket-reference-rejected: only same-instrument live
        # prices are valid trigger references: the symbol as given and the
        # same symbol with "/" removed. A live price present only under a
        # different-instrument key (the settlement-stripped spot form) is
        # NOT used: the mark of the position is the reference, with the
        # degradation line and no cross-instrument line.
        position = {"markPrice": 100.0}
        for key in ("BTC/USDT:USDT", "BTCUSDT:USDT"):
            bot = self._price_bot({key: 101.0}, {key: monotonic_now()})
            self.assertEqual(
                _trigger_reference_price(bot, "BTC/USDT:USDT", position), 101.0
            )
            self.assertFalse(
                any("mark" in message for message in self._logged_messages(bot))
            )
        for key in ("BTC/USDT", "BTCUSDT"):
            bot = self._price_bot({key: 101.0}, {key: monotonic_now()})
            self.assertEqual(
                _trigger_reference_price(bot, "BTC/USDT:USDT", position), 100.0
            )
            messages = self._logged_messages(bot)
            self.assertTrue(
                any(
                    "BTC/USDT:USDT" in message and "mark" in message
                    for message in messages
                ),
                messages,
            )
            self.assertFalse(
                any("settlement" in message for message in messages), messages
            )
        # A plain (normalized) symbol keeps its own two same-instrument keys.
        for key in ("BTC/USDT", "BTCUSDT"):
            bot = self._price_bot({key: 101.0}, {key: monotonic_now()})
            self.assertEqual(_trigger_reference_price(bot, "BTC/USDT", position), 101.0)
        bot = self._price_bot({"ETHUSDT": 5.0}, {"ETHUSDT": monotonic_now()})
        self.assertEqual(
            _trigger_reference_price(bot, "BTC/USDT:USDT", position), 100.0
        )
        self.assertTrue(
            any(
                "BTC/USDT:USDT" in message and "mark" in message
                for message in self._logged_messages(bot)
            ),
            self._logged_messages(bot),
        )

    def test_no_degradation_log_when_the_live_map_is_empty(self):
        # The degradation line reports a populated map that yielded nothing;
        # with no live map at all there is nothing to degrade from, so the
        # mark fallback stays silent.
        bot = self._price_bot({}, {})
        self.assertEqual(
            _trigger_reference_price(bot, "BTC/USDT:USDT", {"markPrice": 100.0}),
            100.0,
        )
        self.assertEqual(self._logged_messages(bot), [])

    def test_zero_ticker_max_age_window_means_nothing_is_fresh(self):
        # R3-002: an explicit WS_TICKER_MAX_AGE_SECONDS = 0 is honored as
        # "nothing is fresh"; only None or a non-numeric value falls back to
        # the 15s default.
        prices = {"BTC/USDT": 101.0}
        stamps = {"BTC/USDT": monotonic_now()}
        position = {"markPrice": 100.0}
        with patch.object(Config, "WS_TICKER_MAX_AGE_SECONDS", 0):
            bot = self._price_bot(prices, stamps)
            self.assertEqual(_trigger_reference_price(bot, "BTC/USDT", position), 100.0)
        for fallback in (None, "not-a-number"):
            with patch.object(Config, "WS_TICKER_MAX_AGE_SECONDS", fallback):
                bot = self._price_bot(prices, stamps)
                self.assertEqual(
                    _trigger_reference_price(bot, "BTC/USDT", position), 101.0
                )

    def test_future_stamp_is_not_fresh(self):
        # R4-stamp-clock-assumption: only 0.0 <= age <= max_age is fresh. A
        # stamp ahead of the monotonic clock (e.g. written with a wall clock)
        # is untrusted and fails closed to the mark price.
        position = {"markPrice": 100.0}
        bot = self._price_bot(
            {"BTC/USDT": 101.0}, {"BTC/USDT": monotonic_now() + 600.0}
        )
        self.assertEqual(_trigger_reference_price(bot, "BTC/USDT", position), 100.0)
        bot = self._price_bot({"BTC/USDT": 101.0}, {"BTC/USDT": monotonic_now()})
        self.assertEqual(_trigger_reference_price(bot, "BTC/USDT", position), 101.0)
        bot = self._price_bot(
            {"BTC/USDT": 101.0}, {"BTC/USDT": monotonic_now() - 600.0}
        )
        self.assertEqual(_trigger_reference_price(bot, "BTC/USDT", position), 100.0)

    def test_degradation_log_latches_per_symbol_and_rearms_on_fresh_price(self):
        # T8/R3-log-repeat/R1-degradation-log-race/R4-001: the degradation
        # line is a state transition, not a per-call print. Exactly one line
        # when the symbol enters the degraded state, silent while it stays
        # degraded, and re-armed when a fresh price is found again.
        position = {"markPrice": 100.0}
        bot = self._price_bot({"ETHUSDT": 5.0}, {"ETHUSDT": monotonic_now()})
        for _ in range(3):
            self.assertEqual(
                _trigger_reference_price(bot, "BTC/USDT:USDT", position), 100.0
            )
        self.assertEqual(
            len([m for m in self._logged_messages(bot) if "mark" in m]),
            1,
            self._logged_messages(bot),
        )
        # A fresh hit re-arms the latch for the next degradation.
        bot.live_prices["BTC/USDT:USDT"] = 101.0
        bot.live_prices_ts["BTC/USDT:USDT"] = monotonic_now()
        self.assertEqual(
            _trigger_reference_price(bot, "BTC/USDT:USDT", position), 101.0
        )
        del bot.live_prices["BTC/USDT:USDT"]
        del bot.live_prices_ts["BTC/USDT:USDT"]
        for _ in range(2):
            self.assertEqual(
                _trigger_reference_price(bot, "BTC/USDT:USDT", position), 100.0
            )
        self.assertEqual(
            len([m for m in self._logged_messages(bot) if "mark" in m]),
            2,
            self._logged_messages(bot),
        )

    def test_degradation_latch_set_is_bounded(self):
        # T8/R4-001 + T9/R1-latch-clear-relog/R3-002/R4-002/R2-001: the
        # per-symbol latch is bounded, so a long multi-symbol outage cannot
        # grow it without bound: at the bound ONE entry is evicted instead
        # of clearing the set, so the other symbols stay latched and silent;
        # the evicted symbol may re-enter once and evict one more entry.
        position = {"markPrice": 100.0}
        bot = self._price_bot({"ETHUSDT": 5.0}, {"ETHUSDT": monotonic_now()})
        old = {f"OLD{i}" for i in range(1000)}
        bot.ticker_reference_degraded_symbols = set(old)
        self.assertEqual(
            _trigger_reference_price(bot, "BTC/USDT:USDT", position), 100.0
        )
        latch = bot.ticker_reference_degraded_symbols
        self.assertIn("BTC/USDT:USDT", latch)
        # One arbitrary OLD symbol was evicted; the other 999 stay latched.
        self.assertEqual(len(latch - old), 1)
        self.assertEqual(len(old & latch), 999)
        self.assertLessEqual(len(latch), 1000)
        # The single evicted symbol re-enters once, evicting one more entry.
        evicted = old - latch
        self.assertEqual(len(evicted), 1)
        evicted_symbol = next(iter(evicted))
        self.assertEqual(_trigger_reference_price(bot, evicted_symbol, position), 100.0)
        latch = bot.ticker_reference_degraded_symbols
        self.assertIn(evicted_symbol, latch)
        self.assertEqual(len(latch), 1000)

    def test_zero_or_negative_window_rejects_age_exactly_zero(self):
        # T8/R2-001: an explicit zero (or negative) freshness window means
        # "nothing is fresh", enforced before any freshness comparison, so a
        # stamp at exactly the reference clock (age == 0.0) is not accepted.
        now = 4321.0
        prices = {"BTC/USDT": 101.0}
        stamps = {"BTC/USDT": now}
        position = {"markPrice": 100.0}
        for window in (0, -5.0):
            with self.subTest(window=window):
                with (
                    patch.object(Config, "WS_TICKER_MAX_AGE_SECONDS", window),
                    patch("core.bot_wallet_sync.monotonic_now", return_value=now),
                ):
                    bot = self._price_bot(prices, stamps)
                    self.assertEqual(
                        _trigger_reference_price(bot, "BTC/USDT", position), 100.0
                    )

    def test_settlement_stripped_key_is_rejected_as_cross_instrument(self):
        # T9/R1-crossmarket-reference-still-used, closed by rejection: a live
        # price available only under a different-instrument key (the
        # settlement-stripped spot form) is NOT a perp trigger reference: the
        # mark of the position is returned and no cross-instrument line is
        # emitted. A hit under the symbol's own same-instrument keys (or a
        # plain symbol's own keys) is used silently.
        position = {"markPrice": 100.0}
        for key in ("BTC/USDT", "BTCUSDT"):
            bot = self._price_bot({key: 101.0}, {key: monotonic_now()})
            self.assertEqual(
                _trigger_reference_price(bot, "BTC/USDT:USDT", position), 100.0
            )
            messages = self._logged_messages(bot)
            # T10/R2-001: assert the ABSENCE of any extra line by shape, not by
            # a word: only the single latched degradation line may be emitted,
            # so a future cross-instrument warning in any wording fails here.
            self.assertEqual(
                len(messages),
                1,
                f"only the degradation line is allowed, got {messages}",
            )
            self.assertIn("sin precio fresco", messages[0])
            self.assertTrue(
                any(
                    "BTC/USDT:USDT" in message and "mark" in message
                    for message in messages
                ),
                messages,
            )
        for symbol, key in (
            ("BTC/USDT:USDT", "BTC/USDT:USDT"),
            ("BTC/USDT:USDT", "BTCUSDT:USDT"),
            ("BTC/USDT", "BTC/USDT"),
            ("BTC/USDT", "BTCUSDT"),
        ):
            bot = self._price_bot({key: 101.0}, {key: monotonic_now()})
            self.assertEqual(_trigger_reference_price(bot, symbol, position), 101.0)
            self.assertFalse(
                any("settlement" in message for message in self._logged_messages(bot))
            )


class HardSlCoverageParityTest(unittest.TestCase):
    """T1 Phase B: `_hard_sl_order_covers_trade` parity with the pure validator.

    One-directional parity: every case the pure validator (structural +
    trigger rule) rejects, the consumer must reject too. The consumer is also
    strictly STRONGER: it binds order identity and whole-position amount on
    top of the pure rule, and `closePosition` waives only the amount check.
    """

    TICK = 0.01

    def _trade(self, **kw):
        trade = {
            "side": "BUY",
            "sl": 100.0,
            "amount": 10.0,
            "sl_exchange_order_id": "sl-own",
            "sl_client_order_id": "SL_OWN",
        }
        trade.update(kw)
        return trade

    def _order(self, **kw):
        base = {
            "id": "sl-own",
            "clientOrderId": "SL_OWN",
            "symbol": "BTC/USDT",
            "type": "STOP_MARKET",
            "side": "SELL",
            "reduceOnly": True,
            "amount": 10.0,
            "stopPrice": 100.0,
        }
        base.update(kw)
        return base

    def _pure_rejects(self, order, trade, tick=TICK):
        if not hard_sl_protective_order(order, trade):
            return True
        ok, _ = hard_sl_trigger_adequate(
            order,
            expected_sl_side=sl_side_for_trade_side(str(trade.get("side") or "")),
            expected_stop_price=trade.get("sl"),
            price_tick=tick,
        )
        return not ok

    def test_consumer_rejects_every_case_the_pure_validator_rejects(self):
        no_trigger = {k: v for k, v in self._order().items() if k != "stopPrice"}
        cases = [
            ("wrong_type_stop_limit", self._order(type="STOP_LIMIT"), self._trade()),
            (
                "wrong_type_trailing",
                self._order(type="TRAILING_STOP_MARKET"),
                self._trade(),
            ),
            ("not_reduce_only", self._order(reduceOnly=False), self._trade()),
            ("wrong_side", self._order(side="BUY"), self._trade()),
            ("missing_trigger", no_trigger, self._trade()),
            ("zero_trigger", self._order(stopPrice=0), self._trade()),
            (
                "negative_trigger",
                self._order(stopPrice=-100.0),
                self._trade(),
            ),
            ("nan_trigger", self._order(stopPrice="NaN"), self._trade()),
            (
                "contradictory_trigger",
                self._order(triggerPrice=100.0, stopPrice="100.01"),
                self._trade(),
            ),
            (
                "laxer_beyond_one_tick_buy",
                self._order(stopPrice=99.5),
                self._trade(),
            ),
            (
                "laxer_beyond_one_tick_sell",
                self._order(side="BUY", stopPrice=100.5),
                self._trade(side="SELL"),
            ),
            (
                "generic_price_is_not_a_trigger",
                {**no_trigger, "price": 100.0},
                self._trade(),
            ),
            (
                "invalid_recorded_sl",
                self._order(),
                self._trade(sl=None),
            ),
            (
                # closePosition waives only the amount check: a weak trigger
                # stays rejected by the pure rule and by the consumer alike.
                "close_position_with_weak_trigger",
                self._order(closePosition=True, amount=1.0, stopPrice=99.5),
                self._trade(),
            ),
            ("order_not_a_dict", None, self._trade()),
        ]
        for name, order, trade in cases:
            with self.subTest(case=name):
                # Parity premise: the pure rule itself rejects this input.
                self.assertTrue(self._pure_rejects(order, trade))
                self.assertFalse(
                    _hard_sl_order_covers_trade(
                        order, trade, {"amount": 10.0}, price_tick=self.TICK
                    )
                )

    def test_consumer_binds_identity_and_amount_beyond_the_pure_validator(self):
        no_amount = self._trade()
        no_amount.pop("amount")
        cases = [
            # The pure validator accepts all of these; the consumer decides.
            ("foreign_exchange_id", self._order(id="sl-foreign"), self._trade(), False),
            (
                "foreign_client_order_id",
                self._order(clientOrderId="EXT-OTHER"),
                self._trade(),
                False,
            ),
            ("partial_amount", self._order(amount=5.0), self._trade(), False),
            ("full_coverage_matching_identity", self._order(), self._trade(), True),
            (
                "amount_read_from_position_info",
                self._order(),
                no_amount,
                True,
            ),
            (
                "close_position_waives_the_amount_check",
                self._order(closePosition=True, amount=1.0),
                self._trade(),
                True,
            ),
        ]
        for name, order, trade, expected in cases:
            with self.subTest(case=name):
                self.assertFalse(self._pure_rejects(order, trade))
                self.assertEqual(
                    _hard_sl_order_covers_trade(
                        order, trade, {"amount": 10.0}, price_tick=self.TICK
                    ),
                    expected,
                )


class FindVerifiedHardSlOrderTest(unittest.TestCase):
    """T1 Phase B: verification returns an order only when coverage holds.

    Deterministic fakes: an in-memory order book and market metadata; no
    network, no clock. A lookup failure fails closed (HALT), never credits a
    stop it could not inspect.
    """

    def setUp(self):
        p = patch.object(Config, "PAPER_MODE", False)
        p.start()
        self.addCleanup(p.stop)
        for name in ("append_execution_event", "send_telegram_msg"):
            p = patch(f"core.bot_wallet_sync.{name}")
            p.start()
            self.addCleanup(p.stop)

    def _order(self, **kw):
        base = {
            "id": "sl-own",
            "clientOrderId": "SL_OWN",
            "symbol": "BTC/USDT",
            "type": "STOP_MARKET",
            "side": "SELL",
            "reduceOnly": True,
            "amount": 10.0,
            "stopPrice": 100.0,
        }
        base.update(kw)
        return base

    def _trade(self, **kw):
        trade = {
            "side": "BUY",
            "sl": 100.0,
            "amount": 10.0,
            "sl_exchange_order_id": "sl-own",
            "sl_client_order_id": "SL_OWN",
        }
        trade.update(kw)
        return trade

    def _bot(self, book=(), fetch=None):
        if fetch is None:

            def fetch(_symbol=None):
                return list(book)

        bot = SimpleNamespace(
            db_lock=RLock(),
            is_paused=False,
            integrity_lock_active=False,
            halt_system_active=False,
            log=MagicMock(),
            brain=SimpleNamespace(save_error_snapshot=MagicMock()),
            execution=SimpleNamespace(
                exchange=SimpleNamespace(
                    markets={
                        "BTC/USDT": {
                            "info": {
                                "filters": [
                                    {
                                        "filterType": "PRICE_FILTER",
                                        "tickSize": "0.01",
                                    }
                                ]
                            }
                        }
                    }
                ),
                fetch_open_orders=fetch,
            ),
        )
        return bot

    def test_covering_stop_is_returned_only_when_coverage_holds(self):
        for name, order in (
            ("covering", self._order()),
            ("weak_trigger", self._order(stopPrice=96.0)),
            ("partial_amount", self._order(amount=5.0)),
            (
                "foreign_identity",
                self._order(id="sl-foreign", clientOrderId="EXT-OTHER"),
            ),
            (
                "missing_trigger",
                {k: v for k, v in self._order().items() if k != "stopPrice"},
            ),
        ):
            with self.subTest(case=name):
                bot = self._bot(book=[order])
                found = _find_verified_hard_sl_order(
                    bot, "BTC/USDT", self._trade(), {"amount": 10.0}
                )
                if name == "covering":
                    self.assertIs(found, order)
                else:
                    self.assertIsNone(found)
                    self.assertFalse(bot.is_paused)
                    self.assertFalse(bot.halt_system_active)

    def test_lookup_failure_halts_instead_of_guessing(self):
        def _raise(_symbol=None):
            raise RuntimeError("book unreadable")

        bot = self._bot(fetch=_raise)
        found = _find_verified_hard_sl_order(
            bot, "BTC/USDT", self._trade(), {"amount": 10.0}
        )
        self.assertEqual(found, "HALT")
        self.assertTrue(bot.is_paused)
        self.assertTrue(bot.integrity_lock_active)
        self.assertTrue(bot.halt_system_active)
        self.assertTrue(bot.brain.save_error_snapshot.called)

    def test_paper_and_shadow_never_inspect_the_book(self):
        calls = []

        def _fetch(_symbol=None):
            calls.append("fetch")
            return [self._order()]

        bot = self._bot(fetch=_fetch)
        with patch.object(Config, "PAPER_MODE", True):
            self.assertIsNone(
                _find_verified_hard_sl_order(
                    bot, "BTC/USDT", self._trade(), {"amount": 10.0}
                )
            )
        self.assertIsNone(
            _find_verified_hard_sl_order(
                bot,
                "BTC/USDT",
                self._trade(is_shadow=True),
                {"amount": 10.0},
            )
        )
        self.assertEqual(calls, [])


class EnsureHardSlAttachedEmergencyRetentionTest(unittest.TestCase):
    """T1 Phase B: deterministic emergency-retention fixtures.

    Explicit market prices and amounts only (entry 100.0, SL 99.5, tick 0.01,
    size 10.0): no timing dependence, no network. The observable outcomes: a
    verified stop is retained and never cancelled, an unverified one is not
    credited, and no automatic flatten happens while verified protection
    exists; without verifiable protection the emergency fail-safe fires.
    """

    def setUp(self):
        p = patch.object(Config, "PAPER_MODE", False)
        p.start()
        self.addCleanup(p.stop)
        for name in ("append_execution_event", "send_telegram_msg"):
            p = patch(f"core.bot_wallet_sync.{name}")
            p.start()
            self.addCleanup(p.stop)
        emergency = patch("core.bot_wallet_sync._emergency_market_close_unprotected")
        self.emergency = emergency.start()
        self.addCleanup(emergency.stop)

    def _bot(self, book, place):
        trade = {
            "side": "BUY",
            "entry": 100.0,
            "sl": 99.5,
            "amount": 10.0,
            "status": "OPEN",
            "trade_key": "BTC/USDT",
            "sl_exchange_order_id": "sl-weak",
            "entry_client_order_id": "ENTRY-1",
        }
        bot = SimpleNamespace(
            lock=RLock(),
            db_lock=RLock(),
            active_trades={"BTC/USDT": trade},
            is_paused=False,
            integrity_lock_active=False,
            halt_system_active=False,
            log=MagicMock(),
            brain=SimpleNamespace(
                save_active_trade_state=MagicMock(return_value=True),
                save_error_snapshot=MagicMock(),
            ),
            execution=SimpleNamespace(
                exchange=SimpleNamespace(
                    markets={
                        "BTC/USDT": {
                            "info": {
                                "filters": [
                                    {
                                        "filterType": "PRICE_FILTER",
                                        "tickSize": "0.01",
                                    }
                                ]
                            }
                        }
                    }
                ),
                fetch_open_orders=lambda _s=None: list(book),
                place_hard_sl=MagicMock(side_effect=place),
                cancel_order=MagicMock(),
                last_hard_sl_error="",
            ),
        )
        return bot, trade

    def _weak_stop(self):
        return {
            "id": "sl-weak",
            "symbol": "BTC/USDT",
            "type": "STOP_MARKET",
            "side": "SELL",
            "reduceOnly": True,
            "amount": 10.0,
            "stopPrice": 96.0,
        }

    def _rejecting_place(self):
        def _place(symbol, side, amount, price, **_kw):
            return None

        return _place

    def test_verified_fallback_stop_is_retained_and_never_flattened(self):
        kept = {
            "id": "sl-keep",
            "clientOrderId": "EXT-KEEP",
            "symbol": "BTC/USDT",
            "type": "STOP_MARKET",
            "side": "SELL",
            "reduceOnly": True,
            "amount": 10.0,
            "stopPrice": 99.5,
        }
        # The verifier itself decides what counts as verified protection.
        verified = most_protective_verified_stop([kept], "BUY", 10.0)
        self.assertIsNotNone(verified)
        bot, trade = self._bot(
            book=[self._weak_stop(), kept], place=self._rejecting_place()
        )
        bot.execution.last_hard_sl_error = "-2021 Order would immediately trigger"
        fallback = {"stop": verified}

        result = _ensure_hard_sl_attached(
            bot, "BTC/USDT", trade, {"amount": 10.0}, fallback=fallback
        )

        self.assertFalse(result)  # no emergency close was ordered
        self.assertTrue(fallback["retained"])
        self.assertEqual(trade["sl_exchange_order_id"], "sl-keep")
        self.assertEqual(trade["sl_client_order_id"], "EXT-KEEP")
        self.assertEqual(trade["sl"], 99.5)  # the real retained trigger
        self.emergency.assert_not_called()
        bot.execution.cancel_order.assert_not_called()
        bot.execution.place_hard_sl.assert_called_once()

    def test_unverified_fallback_stop_is_not_credited_and_fail_safe_flattens(self):
        partial = {
            "id": "sl-partial",
            "symbol": "BTC/USDT",
            "type": "STOP_MARKET",
            "side": "SELL",
            "reduceOnly": True,
            "amount": 5.0,
            "stopPrice": 99.5,
        }
        # A partial stop is not verifiable full coverage.
        self.assertIsNone(most_protective_verified_stop([partial], "BUY", 10.0))
        bot, trade = self._bot(
            book=[self._weak_stop(), partial], place=self._rejecting_place()
        )
        bot.execution.last_hard_sl_error = "-2021 Order would immediately trigger"
        fallback = {"stop": None}

        result = _ensure_hard_sl_attached(
            bot, "BTC/USDT", trade, {"amount": 10.0}, fallback=fallback
        )

        self.assertTrue(result)  # the emergency fail-safe fired
        self.emergency.assert_called_once()
        args = self.emergency.call_args.args
        self.assertEqual(args[1], "BTC/USDT")
        self.assertEqual(args[3], 10.0)
        self.assertIn("-2021", args[4])
        # The unverified stop is not credited: the stale identity is untouched.
        self.assertEqual(trade["sl_exchange_order_id"], "sl-weak")
        self.assertFalse(fallback.get("retained"))
        bot.execution.cancel_order.assert_not_called()

    def test_non_covering_recorded_stop_is_repaired_create_validate_cancel(self):
        ack = {
            "id": "sl-new",
            "symbol": "BTC/USDT",
            "type": "STOP_MARKET",
            "side": "sell",
            "amount": 10.0,
            "status": "open",
            "info": {"reduceOnly": True},
            "stopPrice": 99.5,
        }

        def _place(symbol, side, amount, price, **_kw):
            return dict(ack)

        bot, trade = self._bot(book=[self._weak_stop()], place=_place)

        result = _ensure_hard_sl_attached(bot, "BTC/USDT", trade, {"amount": 10.0})

        self.assertFalse(result)
        self.assertEqual(trade["sl_exchange_order_id"], "sl-new")
        place_call = bot.execution.place_hard_sl.call_args
        self.assertEqual(place_call.args[:4], ("BTC/USDT", "BUY", 10.0, 99.5))
        # The stale stop is cancelled only AFTER the replacement is validated.
        bot.execution.cancel_order.assert_called_once_with("BTC/USDT", "sl-weak")
        self.emergency.assert_not_called()


if __name__ == "__main__":
    unittest.main()
