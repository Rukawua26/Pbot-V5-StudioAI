"""Section-D adoption guard: never skip legitimate work, stop at every boundary."""

import unittest
from threading import RLock
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from config import Config
from core.bot_wallet_sync import _adoption_boundary_open, sync_wallet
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


if __name__ == "__main__":
    unittest.main()
