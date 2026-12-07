"""T3 (S4/S8): final REAL nominal risk is bounded by the combined risk budget.

Budget = min(balance * RISK_PER_TRADE_PCT, MAX_RISK_USD when enabled). PAPER and
SHADOW keep their previous behaviour exactly (explicit regressions below).
"""

import unittest
from contextlib import ExitStack
from threading import RLock
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, patch

from core.trade_manager import execute_order

VETO_REASON = "FINAL_RISK_BUDGET_EXCEEDED"
INPUT_REASON = "REAL_RISK_INPUT_INVALID"
VETO_EVENT = "REAL_RISK_BUDGET_VETO"
INPUT_EVENT = "REAL_RISK_INPUT_INVALID"


def _make_bot(
    *,
    balance,
    sizing,
    sl_val=99.0,
    ticker_price=100.0,
    kelly_sizing=None,
    reduced_symbols=(),
    reduced_mult=1.0,
):
    bot = SimpleNamespace(
        log=MagicMock(),
        lock=RLock(),
        db_lock=RLock(),
        balance=balance,
        available_balance=balance,
        is_paused=False,
        circuit_breaker_active=False,
        integrity_lock_active=False,
        halt_system_active=False,
        instance_uuid="test-inst-uuid",
        ghost_model=object(),
        last_entry_open_ts=0.0,
        last_shadow_signal_ts=0.0,
        _symbol_reduced_size_mult=reduced_mult,
        market_btc_change_tf=0.0,
        cooldown_pairs={},
        active_trades={},
        _load_runtime_symbol_controls=lambda: {
            "blocked": set(),
            "reduced": set(reduced_symbols),
        },
        _get_base_coin=lambda s: s.split("/")[0],
        get_current_balance=lambda: balance,
        ws_manager=SimpleNamespace(get_l2_state=lambda _s: {}),
        brain=SimpleNamespace(
            get_genetic_params=lambda _s: {},
            get_stats_by_trend=lambda: {},
            save_active_trade_state=MagicMock(return_value=True),
            save_error_snapshot=MagicMock(),
            delete_active_trade_state=MagicMock(),
            log_signal_alert=MagicMock(),
            update_signal_alert_status=MagicMock(),
        ),
        data_service=SimpleNamespace(sanitize_context=lambda ctx: ctx or {}),
        risk_engine=SimpleNamespace(
            calculate_position_size_by_stop=MagicMock(return_value=sizing),
            get_exit_levels=lambda **kw: (sl_val, 120.0, "STD"),
            check_market_safety=lambda *a, **kw: (True, "OK", 80),
        ),
        execution=SimpleNamespace(
            exchange=object(),
            fetch_ticker=lambda _s: {"last": ticker_price},
            set_leverage=MagicMock(return_value=True),
            create_precision_order=MagicMock(
                side_effect=lambda _s, _side, amount, price, *a, **kw: {
                    "id": "real-o1",
                    "status": "closed",
                    "filled": amount,
                    "average": price,
                }
            ),
            place_hard_sl=MagicMock(
                side_effect=lambda symbol, side, amount, stop_price, **kw: {
                    "id": "sl-1",
                    "symbol": symbol,
                    "type": "STOP_MARKET",
                    "side": "sell" if str(side).lower() == "buy" else "buy",
                    "amount": amount,
                    "stopPrice": stop_price,
                    "status": "open",
                    "info": {"reduceOnly": True},
                }
            ),
        ),
    )
    if kelly_sizing is not None:
        # Older/alternate engines expose only the Kelly entry point.
        bot.risk_engine.calculate_position_size_by_stop = None
        bot.risk_engine.calculate_position_size = MagicMock(return_value=kelly_sizing)
    return bot


class RealFinalRiskBudgetTest(unittest.TestCase):
    def _run(
        self,
        *,
        mode,
        balance=100.0,
        sizing=(1.0, 100.0),
        override=0.0,
        price=100.0,
        sl_val=99.0,
        ticker_price=100.0,
        mirror=False,
        symbol="SOL/USDT",
        atr_pct=0.01,
        config_pins=None,
        kelly_sizing=None,
        reduced_symbols=(),
        reduced_mult=1.0,
        side="BUY",
        final_risk_usd=None,
    ):
        """Run execute_order with pinned config; returns (result, bot, events)."""
        bot = _make_bot(
            balance=balance,
            sizing=sizing,
            sl_val=sl_val,
            ticker_price=ticker_price,
            kelly_sizing=kelly_sizing,
            reduced_symbols=reduced_symbols,
            reduced_mult=reduced_mult,
        )
        events = []
        pins = {
            "PAPER_MODE": mode != "REAL",
            "MAX_RISK_USD": 2.0,
            "RISK_PER_TRADE_PCT": 0.01,
            "MIN_NOTIONAL_VALUE": 5.0,
            "MAX_ENTRY_SL_PCT": 10.0,
            "LEVERAGE": 10,
            "NATR_THRESHOLD": 5.0,
            "STRATEGY_ENGINE": "legacy",
            "RISK_REWARD_FILTER_ENABLED": False,
            "MIN_TP_NET_PERCENT": 0.1,
            "GLOBAL_ENTRY_COOLDOWN_SECONDS": 0,
            "REGIME_TUNING_ENABLED": False,
            "REQUIRE_GHOST_MODEL_FOR_TRADING": False,
            "SHADOW_MIRROR_REAL_LIMITS": mirror,
        }
        pins.update(config_pins or {})
        with ExitStack() as stack:
            for key, value in pins.items():
                stack.enter_context(
                    patch(f"core.trade_entry.Config.{key}", value, create=True)
                )
            stack.enter_context(patch("core.trade_entry.send_telegram_msg"))
            stack.enter_context(patch("core.trade_entry.async_crear_tarjeta"))
            stack.enter_context(
                patch(
                    "core.trade_entry.shadow_logger.is_trading_halted",
                    return_value=False,
                )
            )
            if final_risk_usd is not None:
                # Simulates a defective derivation of the nominal risk: the
                # sizing engine still returns a finite amount.
                stack.enter_context(
                    patch(
                        "core.trade_entry._final_nominal_risk_usd",
                        return_value=final_risk_usd,
                        create=True,
                    )
                )
            event_mock = stack.enter_context(
                patch("core.trade_entry.append_execution_event")
            )
            result = execute_order(
                bot,
                symbol,
                side,
                price,
                1.0,
                is_shadow=(mode == "SHADOW"),
                context={
                    "atr_pct": atr_pct,
                    "trend": "RANGO",
                    "spread": 0.0,
                    "prob_final": 75.0,
                },
                override_usd_size=override,
            )
        events = [(c.args[1], c.args[2]) for c in event_mock.call_args_list]
        return result, bot, events

    def _assert_no_order(self, bot):
        bot.execution.create_precision_order.assert_not_called()
        bot.execution.set_leverage.assert_not_called()
        bot.execution.place_hard_sl.assert_not_called()
        self.assertEqual(bot.active_trades, {})

    # --- helper (reuses the sizing budget semantics) ---

    def test_combined_budget_helper_is_min_of_percentage_and_enabled_cap(self):
        from core.risk_engine import combined_risk_budget_usd

        with patch("core.risk_engine.Config.MAX_RISK_USD", 2.0):
            self.assertEqual(combined_risk_budget_usd(100.0, 0.01), 1.0)
            self.assertEqual(combined_risk_budget_usd(1000.0, 0.01), 2.0)
        with patch("core.risk_engine.Config.MAX_RISK_USD", 0.0):
            self.assertEqual(combined_risk_budget_usd(1000.0, 0.01), 10.0)

    # --- REAL: oversize is vetoed ---

    def test_real_override_above_budget_is_vetoed_before_any_order(self):
        # budget = min(100 * 1%, 2.0) = $1.0; override $150 @ stop $1 -> risk $1.5
        # (below MAX_RISK_USD $2, so the old absolute guard does not fire).
        result, bot, events = self._run(mode="REAL", override=150.0)

        self.assertEqual(result, VETO_REASON)
        self._assert_no_order(bot)
        bot.brain.delete_active_trade_state.assert_called_once()
        bot.brain.update_signal_alert_status.assert_any_call(ANY, "VETOED")
        veto = [p for name, p in events if name == VETO_EVENT]
        self.assertEqual(len(veto), 1)
        self.assertEqual(veto[0]["symbol"], "SOL/USDT")
        self.assertAlmostEqual(veto[0]["final_risk_usd"], 1.5)
        self.assertAlmostEqual(veto[0]["risk_budget_usd"], 1.0)
        self.assertTrue(
            any(VETO_REASON in str(c) for c in bot.log.call_args_list),
            "the veto must be logged with its distinct reason",
        )

    def test_real_min_notional_forcing_risk_over_budget_is_vetoed_not_sized_up(self):
        # Exchange minimum forces $5.05 notional (0.0505 @ 100). Stop $3 -> risk
        # $0.1515 > budget min(10 * 1%, 2.0) = $0.10, still below MAX_RISK_USD.
        result, bot, events = self._run(
            mode="REAL",
            balance=10.0,
            sizing=(0.0505, 5.05),
            sl_val=97.0,
        )

        self.assertEqual(result, VETO_REASON)
        self._assert_no_order(bot)
        bot.brain.delete_active_trade_state.assert_called_once()
        veto = [p for name, p in events if name == VETO_EVENT]
        self.assertEqual(len(veto), 1)
        self.assertAlmostEqual(veto[0]["final_risk_usd"], 0.1515)
        self.assertAlmostEqual(veto[0]["risk_budget_usd"], 0.10)
        # The amount handed to the exchange layer was never increased.
        sizing_call = bot.risk_engine.calculate_position_size_by_stop.call_args
        self.assertEqual(sizing_call.kwargs["balance"], 10.0)

    def test_real_engine_min_notional_already_rejected_is_preserved(self):
        from core.risk_engine import RiskEngine

        class Exchange:
            markets = {"BTC/USDT": {}}
            load_markets = MagicMock()

            @staticmethod
            def amount_to_precision(_s, amount):
                return f"{float(amount):.3f}"

        with (
            patch("core.risk_engine.CrashPredictor"),
            patch("core.risk_engine.Config.MIN_NOTIONAL_VALUE", 12.0),
            patch("core.risk_engine.Config.MAX_MARGIN_PERCENT", 100.0),
            patch("core.risk_engine.Config.MAX_RISK_USD", 2.0),
            patch("core.risk_engine.Config.RISK_PER_TRADE_PCT", 0.01),
        ):
            engine = RiskEngine(brain=object())
            amount, code = engine.calculate_position_size_by_stop(
                balance=100.0,
                symbol="BTC/USDT",
                entry_price=10.0,
                stop_loss_price=5.0,
                leverage=1,
                exchange=Exchange(),
            )
        self.assertEqual((amount, code), (0.0, -4))

    # --- REAL: within budget is unchanged ---

    def test_real_within_budget_proceeds_with_unchanged_size(self):
        # budget = min(1000 * 1%, 2.0) = $2.0; amount 1.5 @ stop $1 -> risk $1.5.
        result, bot, events = self._run(
            mode="REAL", balance=1000.0, sizing=(1.5, 150.0)
        )

        self.assertNotIn(result, {VETO_REASON, INPUT_REASON})
        bot.execution.create_precision_order.assert_called_once()
        args = bot.execution.create_precision_order.call_args.args
        self.assertEqual(args[:4], ("SOL/USDT", "BUY", 1.5, 100.0))
        self.assertEqual([n for n, _ in events if n in {VETO_EVENT, INPUT_EVENT}], [])

    def test_real_risk_equal_to_budget_is_not_vetoed(self):
        # Exactly the cap: amount 2.0 @ stop $1 -> risk $2.0 == budget.
        result, bot, _events = self._run(
            mode="REAL", balance=1000.0, sizing=(2.0, 200.0)
        )

        self.assertNotIn(result, {VETO_REASON, INPUT_REASON})
        bot.execution.create_precision_order.assert_called_once()

    # --- REAL: invalid financial inputs fail closed ---

    def test_real_invalid_balance_fails_closed(self):
        for balance in (None, float("nan"), float("inf")):
            with self.subTest(balance=balance):
                result, bot, events = self._run(mode="REAL", balance=balance)
                self.assertEqual(result, INPUT_REASON)
                self._assert_no_order(bot)
                self.assertIn(INPUT_EVENT, [n for n, _ in events])
        for balance in (0.0, -5.0):
            with self.subTest(balance=balance):
                result, bot, _events = self._run(mode="REAL", balance=balance)
                self.assertEqual(result, "INSUFFICIENT_BALANCE_MIN_NOTIONAL")
                self._assert_no_order(bot)

    def test_real_invalid_price_fails_closed(self):
        for bad in (None, float("nan"), 0.0, -1.0):
            with self.subTest(price=bad):
                result, bot, events = self._run(
                    mode="REAL", price=bad, ticker_price=bad
                )
                self.assertEqual(result, INPUT_REASON)
                self._assert_no_order(bot)
                self.assertIn(INPUT_EVENT, [n for n, _ in events])

    def test_real_invalid_stop_distance_fails_closed(self):
        # None / NaN / <= 0 stop, or a stop equal to the entry (zero distance).
        for bad_sl in (None, float("nan"), 0.0, -1.0, 100.0):
            with self.subTest(sl_val=bad_sl):
                result, bot, events = self._run(mode="REAL", sl_val=bad_sl)
                self.assertEqual(result, INPUT_REASON)
                self._assert_no_order(bot)
                # Rejected before any pending intent was persisted.
                bot.brain.save_active_trade_state.assert_not_called()
                bot.brain.update_signal_alert_status.assert_any_call(ANY, "DISCARDED")
                self.assertIn(INPUT_EVENT, [n for n, _ in events])

    def test_real_invalid_quantity_fails_closed(self):
        for amount in (None, float("nan"), float("inf")):
            with self.subTest(amount=amount):
                result, bot, events = self._run(mode="REAL", sizing=(amount, 100.0))
                self.assertEqual(result, INPUT_REASON)
                self._assert_no_order(bot)
                self.assertIn(INPUT_EVENT, [n for n, _ in events])
        for amount in (0.0, -1.0):
            with self.subTest(amount=amount):
                result, bot, _events = self._run(mode="REAL", sizing=(amount, 100.0))
                self.assertEqual(result, "SIZE_ERROR")
                self._assert_no_order(bot)

    def test_real_non_finite_notional_fails_closed(self):
        # A defective sizing engine can return a finite positive amount with a
        # NaN/inf notional, which slips past the amount checks. The notional is
        # itself a REAL financial input and must fail closed before any order.
        for bad_notional in (float("nan"), float("inf")):
            with self.subTest(notional=bad_notional):
                result, bot, events = self._run(
                    mode="REAL", balance=1000.0, sizing=(1.0, bad_notional)
                )
                self.assertEqual(result, INPUT_REASON)
                self._assert_no_order(bot)
                invalid = [p for name, p in events if name == INPUT_EVENT]
                self.assertEqual(len(invalid), 1)
                self.assertEqual(invalid[0]["invalid_fields"], ["notional"])
                self.assertEqual(invalid[0]["site"], "final")

    # --- PAPER and SHADOW: current behaviour is preserved ---

    def test_paper_oversize_override_keeps_current_behaviour(self):
        result, bot, events = self._run(mode="PAPER", override=150.0)

        self.assertEqual(result, "OK")
        trade = bot.active_trades["SOL/USDT"]
        self.assertAlmostEqual(trade["size_usd"], 150.0)
        self.assertAlmostEqual(trade["amount"], 1.5)
        self.assertTrue(trade["simulated_real"])
        bot.execution.create_precision_order.assert_not_called()
        self.assertEqual([n for n, _ in events if n in {VETO_EVENT, INPUT_EVENT}], [])

    def test_paper_min_notional_forced_risk_keeps_current_behaviour(self):
        result, bot, events = self._run(
            mode="PAPER", balance=10.0, sizing=(0.0505, 5.05), sl_val=97.0
        )

        self.assertEqual(result, "OK")
        trade = bot.active_trades["SOL/USDT"]
        self.assertAlmostEqual(trade["size_usd"], 5.05)
        self.assertAlmostEqual(trade["amount"], 0.0505)
        self.assertEqual([n for n, _ in events if n in {VETO_EVENT, INPUT_EVENT}], [])

    def test_shadow_oversize_scenarios_keep_current_behaviour(self):
        for mirror in (False, True):
            with self.subTest(mirror=mirror, case="override"):
                result, bot, events = self._run(
                    mode="SHADOW", override=150.0, mirror=mirror
                )
                self.assertEqual(result, "OK")
                trade = bot.active_trades["SOL/USDT"]
                self.assertTrue(trade["is_shadow"])
                self.assertAlmostEqual(trade["size_usd"], 150.0)
                self.assertAlmostEqual(trade["amount"], 1.5)
                bot.execution.create_precision_order.assert_not_called()
                self.assertEqual(
                    [n for n, _ in events if n in {VETO_EVENT, INPUT_EVENT}], []
                )
            with self.subTest(mirror=mirror, case="min_notional"):
                result, bot, events = self._run(
                    mode="SHADOW",
                    balance=10.0,
                    sizing=(0.0505, 5.05),
                    sl_val=97.0,
                    mirror=mirror,
                )
                self.assertEqual(result, "OK")
                trade = bot.active_trades["SOL/USDT"]
                self.assertAlmostEqual(trade["size_usd"], 5.05)
                self.assertAlmostEqual(trade["amount"], 0.0505)
                self.assertEqual(
                    [n for n, _ in events if n in {VETO_EVENT, INPUT_EVENT}], []
                )

    def test_shadow_mirror_keeps_existing_absolute_cap_veto(self):
        # Existing mirror behaviour: $5 risk > MAX_RISK_USD $2 -> FINAL_RISK_TOO_HIGH.
        result, bot, events = self._run(
            mode="SHADOW", balance=1000.0, sizing=(5.0, 500.0), mirror=True
        )

        self.assertEqual(result, "FINAL_RISK_TOO_HIGH")
        self.assertEqual([n for n, _ in events if n in {VETO_EVENT, INPUT_EVENT}], [])

    # --- S4/S8: boundaries the verifier only proved with throwaway probes ---

    def test_real_percentage_budget_boundary_with_usd_cap_disabled(self):
        # MAX_RISK_USD disabled -> budget is the percentage alone: 1000 * 1% = $10.
        # Stop distance is $1, so the risk equals the amount in units.
        pins = {"MAX_RISK_USD": 0.0, "RISK_PER_TRADE_PCT": 0.01}

        result, bot, events = self._run(
            mode="REAL", balance=1000.0, sizing=(10.0, 1000.0), config_pins=pins
        )
        self.assertNotIn(result, {VETO_REASON, INPUT_REASON, "FINAL_RISK_TOO_HIGH"})
        bot.execution.create_precision_order.assert_called_once()
        self.assertEqual(bot.execution.create_precision_order.call_args.args[2], 10.0)
        self.assertEqual([n for n, _ in events if n in {VETO_EVENT, INPUT_EVENT}], [])

        # 1e-6 above the budget must be vetoed with no order call.
        result, bot, events = self._run(
            mode="REAL",
            balance=1000.0,
            sizing=(10.000001, 1000.0001),
            config_pins=pins,
        )
        self.assertEqual(result, VETO_REASON)
        self._assert_no_order(bot)
        veto = [p for name, p in events if name == VETO_EVENT]
        self.assertEqual(len(veto), 1)
        self.assertAlmostEqual(veto[0]["final_risk_usd"], 10.000001)
        self.assertAlmostEqual(veto[0]["risk_budget_usd"], 10.0)

    def test_real_kelly_sizing_path_oversize_risk_is_vetoed(self):
        # Engines without calculate_position_size_by_stop take the Kelly branch.
        result, bot, events = self._run(
            mode="REAL",
            balance=1000.0,
            sizing=(0.0, 0.0),
            kelly_sizing=(20.0, 2000.0),
            config_pins={"MAX_RISK_USD": 0.0, "RISK_PER_TRADE_PCT": 0.01},
        )

        self.assertEqual(result, VETO_REASON)
        self._assert_no_order(bot)
        bot.risk_engine.calculate_position_size.assert_called_once()
        veto = [p for name, p in events if name == VETO_EVENT]
        self.assertEqual(len(veto), 1)
        # amount 20.0 * stop distance 1.0 = risk $20 > budget $10.
        self.assertAlmostEqual(veto[0]["final_risk_usd"], 20.0)
        self.assertAlmostEqual(veto[0]["risk_budget_usd"], 10.0)

    def test_real_invalid_risk_fraction_fails_closed(self):
        for risk_pct in (None, float("nan"), 0):
            with self.subTest(risk_pct=risk_pct):
                result, bot, events = self._run(
                    mode="REAL",
                    balance=1000.0,
                    config_pins={
                        "MAX_RISK_USD": 0.0,
                        "RISK_PER_TRADE_PCT": risk_pct,
                    },
                )
                self.assertEqual(result, INPUT_REASON)
                self._assert_no_order(bot)
                invalid = [p for name, p in events if name == INPUT_EVENT]
                self.assertEqual(len(invalid), 1)
                self.assertEqual(invalid[0]["invalid_fields"], ["risk_fraction"])
                self.assertEqual(invalid[0]["site"], "final")

    def test_real_override_with_tactical_reduction_stays_within_budget(self):
        # Shadow-mirror flag on, REAL override $150 and a $10 stop distance -> the
        # un-reduced risk ($150 / $100 * $10 = $15) is over the $10 budget. The
        # tactical reduction x0.5 must bring the amount actually ordered back
        # under the budget instead of letting the raw override through.
        result, bot, events = self._run(
            mode="REAL",
            balance=1000.0,
            sizing=(9.9, 990.0),
            override=150.0,
            sl_val=90.0,
            mirror=True,
            reduced_symbols=("SOL",),
            reduced_mult=0.5,
            config_pins={"MAX_RISK_USD": 0.0, "RISK_PER_TRADE_PCT": 0.01},
        )

        self.assertNotIn(result, {VETO_REASON, INPUT_REASON, "FINAL_RISK_TOO_HIGH"})
        bot.execution.create_precision_order.assert_called_once()
        ordered_amount = bot.execution.create_precision_order.call_args.args[2]
        self.assertAlmostEqual(ordered_amount, 0.75)
        budget = 1000.0 * 0.01
        self.assertLessEqual(ordered_amount * abs(100.0 - 90.0), budget)
        self.assertEqual([n for n, _ in events if n in {VETO_EVENT, INPUT_EVENT}], [])

    def test_real_entry_degraded_to_shadow_by_volatility_skips_real_budget_veto(self):
        # NATR 6% > NATR_THRESHOLD 5% degrades a REAL request to SHADOW before the
        # final veto, so an oversized $20 risk must behave as a SHADOW trade.
        for mirror in (False, True):
            with self.subTest(mirror=mirror):
                result, bot, events = self._run(
                    mode="REAL",
                    balance=1000.0,
                    sizing=(20.0, 2000.0),
                    mirror=mirror,
                    atr_pct=0.06,
                    config_pins={"MAX_RISK_USD": 0.0, "RISK_PER_TRADE_PCT": 0.01},
                )

                self.assertEqual(result, "OK_DEGRADED: HIGH_VOLATILITY")
                trade = bot.active_trades["SOL/USDT"]
                self.assertTrue(trade["is_shadow"])
                bot.execution.create_precision_order.assert_not_called()
                bot.execution.set_leverage.assert_not_called()
                self.assertEqual(
                    [n for n, _ in events if str(n).startswith("REAL_RISK_")], []
                )

    # --- R1: a contradictory REAL stop direction is invalid input ---

    def test_real_stop_on_wrong_side_of_entry_is_rejected(self):
        # Convention verified in the code: `RiskEngine.get_exit_levels` and the
        # triple_tf polarity guardrail both derive a BUY stop BELOW the entry and
        # a SELL stop ABOVE it. abs(entry - stop) alone turns a contradictory
        # stop into a positive distance, so it must be rejected as invalid input.
        cases = (("BUY", 101.0), ("SELL", 99.0))
        for side, bad_sl in cases:
            with self.subTest(side=side, sl_val=bad_sl):
                result, bot, events = self._run(
                    mode="REAL",
                    balance=1000.0,
                    sizing=(1.5, 150.0),
                    sl_val=bad_sl,
                    side=side,
                )

                self.assertEqual(result, INPUT_REASON)
                self._assert_no_order(bot)
                bot.brain.save_active_trade_state.assert_not_called()
                bot.brain.update_signal_alert_status.assert_any_call(ANY, "DISCARDED")
                invalid = [p for name, p in events if name == INPUT_EVENT]
                self.assertEqual(len(invalid), 1)
                self.assertEqual(invalid[0]["invalid_fields"], ["stop_distance"])
                self.assertEqual(invalid[0]["site"], "sizing")
                self.assertEqual(invalid[0]["side"], side)

    def test_real_stop_on_correct_side_keeps_the_same_order(self):
        # Preservation: the directional rule must not reject the valid side of
        # either direction, and the order sent is byte-identical to before.
        for side, good_sl in (("BUY", 99.0), ("SELL", 101.0)):
            with self.subTest(side=side, sl_val=good_sl):
                result, bot, events = self._run(
                    mode="REAL",
                    balance=1000.0,
                    sizing=(1.5, 150.0),
                    sl_val=good_sl,
                    side=side,
                )

                self.assertNotIn(result, {VETO_REASON, INPUT_REASON})
                bot.execution.create_precision_order.assert_called_once()
                args = bot.execution.create_precision_order.call_args.args
                self.assertEqual(args[:4], ("SOL/USDT", side, 1.5, 100.0))
                sl_call = bot.execution.place_hard_sl.call_args
                self.assertAlmostEqual(sl_call.args[3], good_sl)
                self.assertEqual(bot.active_trades["SOL/USDT"]["sl"], good_sl)
                self.assertEqual(
                    [n for n, _ in events if n in {VETO_EVENT, INPUT_EVENT}], []
                )

    def test_paper_and_shadow_ignore_the_real_stop_side_rule(self):
        # PAPER/SHADOW never run the REAL stop validation: the same
        # contradictory stop keeps its previous simulated behaviour.
        for mode, mirror in (("PAPER", False), ("SHADOW", False), ("SHADOW", True)):
            with self.subTest(mode=mode, mirror=mirror):
                result, bot, events = self._run(mode=mode, sl_val=101.0, mirror=mirror)

                self.assertEqual(result, "OK")
                trade = bot.active_trades["SOL/USDT"]
                self.assertEqual(trade["sl"], 101.0)
                self.assertAlmostEqual(trade["amount"], 1.0)
                bot.execution.create_precision_order.assert_not_called()
                self.assertEqual(
                    [n for n, _ in events if n in {VETO_EVENT, INPUT_EVENT}], []
                )

    # --- R3-001: a non-finite/non-positive final risk is invalid input ---

    def test_real_non_finite_final_risk_fails_closed(self):
        # A NaN risk makes `final_risk_usd > budget` False and silently passes
        # the veto, so the risk figure itself is validated as a financial input.
        # The NaN is injected at the single derivation boundary: the sizing
        # engine still returns a finite amount, so the entry reaches this guard.
        cases = (
            (float("nan"), None),
            (0.0, None),
            (-1.0, None),
            # With the absolute USD cap disabled only the combined budget would
            # look at the figure; a non-finite one is invalid input regardless.
            (float("inf"), {"MAX_RISK_USD": 0.0, "RISK_PER_TRADE_PCT": 0.01}),
        )
        for bad_risk, pins in cases:
            with self.subTest(final_risk_usd=bad_risk):
                result, bot, events = self._run(
                    mode="REAL",
                    balance=1000.0,
                    sizing=(1.5, 150.0),
                    final_risk_usd=bad_risk,
                    config_pins=pins,
                )

                self.assertEqual(result, INPUT_REASON)
                self._assert_no_order(bot)
                # A finite amount reached the final guard and the pending
                # intent was dropped again.
                bot.risk_engine.calculate_position_size_by_stop.assert_called_once()
                bot.brain.delete_active_trade_state.assert_called_once()
                invalid = [p for name, p in events if name == INPUT_EVENT]
                self.assertEqual(len(invalid), 1)
                self.assertEqual(invalid[0]["invalid_fields"], ["final_risk_usd"])
                self.assertEqual(invalid[0]["site"], "final")
                self.assertEqual([p for name, p in events if name == VETO_EVENT], [])

        # Guard ordering pinned: with the absolute USD cap enabled the earlier
        # FINAL_RISK_TOO_HIGH guard still owns an infinite figure and its reason
        # name is unchanged; both routes fail closed with no order.
        result, bot, _events = self._run(
            mode="REAL",
            balance=1000.0,
            sizing=(1.5, 150.0),
            final_risk_usd=float("inf"),
        )
        self.assertEqual(result, "FINAL_RISK_TOO_HIGH")
        self._assert_no_order(bot)


if __name__ == "__main__":
    unittest.main()
