"""Tests for core/execution_safety.hard_sl_ack_looks_valid.

These tests verify defensive validation of HARD SL ACK received from the
exchange. The invariant: an ACK structurally invalid must not be accepted
as protection, even when truthy, to honor "no real position without HARD SL".
"""

import unittest

from core.execution_safety import (
    hard_sl_ack_looks_valid,
    hard_sl_protective_order,
    hard_sl_trigger_adequate,
    sl_side_for_trade_side,
)


def _valid_ack(symbol="BTC/USDT", sl_side="sell", amount=0.5) -> dict:
    return {
        "id": "stop-123",
        "symbol": symbol,
        "type": "STOP_MARKET",
        "side": sl_side,
        "amount": amount,
        "status": "open",
        "info": {"reduceOnly": True},
    }


class HardSlAckValidationTest(unittest.TestCase):
    def test_valid_ack_passes(self):
        ok, reason = hard_sl_ack_looks_valid(
            _valid_ack(),
            expected_symbol="BTC/USDT",
            expected_sl_side="sell",
            expected_amount=0.5,
        )
        self.assertTrue(ok, msg=reason)
        self.assertEqual(reason, "")

    def test_not_dict_fails(self):
        ok, reason = hard_sl_ack_looks_valid(
            None,
            expected_symbol="BTC/USDT",
            expected_sl_side="sell",
            expected_amount=0.5,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "HARD_SL_ACK_NOT_DICT")

    def test_missing_id_fails(self):
        ack = _valid_ack()
        ack["id"] = ""
        ok, reason = hard_sl_ack_looks_valid(
            ack,
            expected_symbol="BTC/USDT",
            expected_sl_side="sell",
            expected_amount=0.5,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "HARD_SL_ACK_MISSING_ID")

    def test_missing_symbol_fails(self):
        ack = _valid_ack()
        del ack["symbol"]
        ok, reason = hard_sl_ack_looks_valid(
            ack,
            expected_symbol="BTC/USDT",
            expected_sl_side="sell",
            expected_amount=0.5,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "HARD_SL_ACK_MISSING_SYMBOL")

    def test_symbol_mismatch_fails(self):
        ack = _valid_ack(symbol="ETH/USDT")
        ok, reason = hard_sl_ack_looks_valid(
            ack,
            expected_symbol="BTC/USDT",
            expected_sl_side="sell",
            expected_amount=0.5,
        )
        self.assertFalse(ok)
        self.assertIn("SYMBOL_MISMATCH", reason)

    def test_missing_side_fails(self):
        ack = _valid_ack()
        del ack["side"]
        ok, reason = hard_sl_ack_looks_valid(
            ack,
            expected_symbol="BTC/USDT",
            expected_sl_side="sell",
            expected_amount=0.5,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "HARD_SL_ACK_MISSING_SIDE")

    def test_side_mismatch_fails(self):
        ack = _valid_ack(sl_side="buy")
        ok, reason = hard_sl_ack_looks_valid(
            ack,
            expected_symbol="BTC/USDT",
            expected_sl_side="sell",
            expected_amount=0.5,
        )
        self.assertFalse(ok)
        self.assertIn("SIDE_MISMATCH", reason)

    def test_reduce_only_false_fails(self):
        ack = _valid_ack()
        ack["info"]["reduceOnly"] = False
        ok, reason = hard_sl_ack_looks_valid(
            ack,
            expected_symbol="BTC/USDT",
            expected_sl_side="sell",
            expected_amount=0.5,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "HARD_SL_ACK_NOT_REDUCE_ONLY")

    def test_missing_or_false_string_reduce_only_fails(self):
        for reduce_only in (None, "false"):
            with self.subTest(reduce_only=reduce_only):
                ack = _valid_ack()
                if reduce_only is None:
                    del ack["info"]["reduceOnly"]
                else:
                    ack["info"]["reduceOnly"] = reduce_only
                ok, reason = hard_sl_ack_looks_valid(
                    ack,
                    expected_symbol="BTC/USDT",
                    expected_sl_side="sell",
                    expected_amount=0.5,
                )
                self.assertFalse(ok)
                self.assertEqual(reason, "HARD_SL_ACK_NOT_REDUCE_ONLY")

    def test_terminal_status_fails(self):
        ack = _valid_ack()
        ack["status"] = "rejected"
        ok, reason = hard_sl_ack_looks_valid(
            ack,
            expected_symbol="BTC/USDT",
            expected_sl_side="sell",
            expected_amount=0.5,
        )
        self.assertFalse(ok)
        self.assertIn("NOT_ACTIVE", reason)

    def test_missing_status_fails(self):
        ack = _valid_ack()
        del ack["status"]
        ok, reason = hard_sl_ack_looks_valid(
            ack,
            expected_symbol="BTC/USDT",
            expected_sl_side="sell",
            expected_amount=0.5,
        )
        self.assertFalse(ok)
        self.assertIn("NOT_ACTIVE", reason)

    def test_wrong_order_type_fails(self):
        ack = _valid_ack()
        ack["type"] = "limit"
        ok, reason = hard_sl_ack_looks_valid(
            ack,
            expected_symbol="BTC/USDT",
            expected_sl_side="sell",
            expected_amount=0.5,
        )
        self.assertFalse(ok)
        self.assertIn("INVALID_TYPE", reason)

    def test_amount_deviation_beyond_tolerance_fails(self):
        ack = _valid_ack(amount=0.8)
        ok, reason = hard_sl_ack_looks_valid(
            ack,
            expected_symbol="BTC/USDT",
            expected_sl_side="sell",
            expected_amount=0.5,
        )
        self.assertFalse(ok)
        self.assertIn("AMOUNT_MISMATCH", reason)

    def test_amount_within_tolerance_passes(self):
        ack = _valid_ack(amount=0.50001)
        ok, _ = hard_sl_ack_looks_valid(
            ack,
            expected_symbol="BTC/USDT",
            expected_sl_side="sell",
            expected_amount=0.5,
        )
        self.assertTrue(ok)

    def test_missing_amount_fails(self):
        ack = _valid_ack()
        del ack["amount"]
        ok, reason = hard_sl_ack_looks_valid(
            ack,
            expected_symbol="BTC/USDT",
            expected_sl_side="sell",
            expected_amount=0.5,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "HARD_SL_ACK_AMOUNT_UNPARSEABLE")

    def test_small_amount_undercoverage_fails_relative_tolerance(self):
        ack = _valid_ack(amount=0.00091)
        ok, reason = hard_sl_ack_looks_valid(
            ack,
            expected_symbol="BTC/USDT",
            expected_sl_side="sell",
            expected_amount=0.001,
        )
        self.assertFalse(ok)
        self.assertIn("AMOUNT_MISMATCH", reason)

    def test_unparseable_amount_fails(self):
        ack = _valid_ack()
        ack["amount"] = "not-a-number"
        ok, reason = hard_sl_ack_looks_valid(
            ack,
            expected_symbol="BTC/USDT",
            expected_sl_side="sell",
            expected_amount=0.5,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "HARD_SL_ACK_AMOUNT_UNPARSEABLE")

    def test_boolean_amount_fails(self):
        for amount in (True, False):
            with self.subTest(amount=amount):
                ack = _valid_ack()
                ack["amount"] = amount
                ack["filled"] = 1.0
                ok, reason = hard_sl_ack_looks_valid(
                    ack,
                    expected_symbol="BTC/USDT",
                    expected_sl_side="sell",
                    expected_amount=1.0,
                )
                self.assertFalse(ok)
                self.assertEqual(reason, "HARD_SL_ACK_AMOUNT_UNPARSEABLE")


class SlSideMappingTest(unittest.TestCase):
    def test_buy_trade_remaps_to_sell_sl(self):
        self.assertEqual(sl_side_for_trade_side("BUY"), "sell")
        self.assertEqual(sl_side_for_trade_side("buy"), "sell")

    def test_sell_trade_remaps_to_buy_sl(self):
        self.assertEqual(sl_side_for_trade_side("SELL"), "buy")
        self.assertEqual(sl_side_for_trade_side("sell"), "buy")

    def test_non_canonical_input_falls_back_to_buy(self):
        # No utilizado en runtime, pero garantizar determinismo
        self.assertEqual(sl_side_for_trade_side("X"), "buy")


class HardSlProtectiveOrderTest(unittest.TestCase):
    def _order(self, **kw):
        base = {
            "id": "sl-1",
            "type": "STOP_MARKET",
            "side": "sell",
            "reduceOnly": True,
            "amount": 1.0,
        }
        base.update(kw)
        return base

    def test_stop_market_reduce_only_counts(self):
        from core.execution_safety import hard_sl_protective_order

        order = self._order()
        trade = {"side": "BUY"}
        self.assertTrue(hard_sl_protective_order(order, trade))

    def test_stop_limit_does_not_count(self):
        from core.execution_safety import hard_sl_protective_order

        order = self._order(type="STOP_LIMIT")
        self.assertFalse(hard_sl_protective_order(order, {"side": "BUY"}))

    def test_any_type_containing_stop_does_not_count(self):
        from core.execution_safety import hard_sl_protective_order

        for bad in ("STOP", "STOP_LOSS", "TRAILING_STOP", "STOP_MARKET_LIMIT"):
            order = self._order(type=bad)
            self.assertFalse(hard_sl_protective_order(order, {"side": "BUY"}), msg=bad)

    def test_missing_reduce_only_does_not_count(self):
        from core.execution_safety import hard_sl_protective_order

        order = self._order(reduceOnly=False)
        self.assertFalse(hard_sl_protective_order(order, {"side": "BUY"}))

    def test_wrong_side_does_not_count(self):
        from core.execution_safety import hard_sl_protective_order

        order = self._order(side="buy")
        self.assertFalse(hard_sl_protective_order(order, {"side": "BUY"}))

    def test_malformed_inputs_do_not_count(self):
        from core.execution_safety import hard_sl_protective_order

        self.assertFalse(hard_sl_protective_order("x", {"side": "BUY"}))
        self.assertFalse(hard_sl_protective_order(self._order(), "x"))
        self.assertFalse(hard_sl_protective_order(None, None))

    def test_stop_market_type_variants(self):
        from core.execution_safety import hard_sl_protective_order

        for variant in ("STOP_MARKET", "stop_market", "STOP-MARKET", "stopmarket"):
            order = self._order(type=variant)
            self.assertTrue(
                hard_sl_protective_order(order, {"side": "BUY"}), msg=variant
            )

    def test_sell_trade_requires_buy_stop(self):
        from core.execution_safety import hard_sl_protective_order

        order = self._order(side="buy", type="STOP_MARKET")
        self.assertTrue(hard_sl_protective_order(order, {"side": "SELL"}))


class HardSlTriggerValidationTest(unittest.TestCase):
    def _validate(self, fields, side="sell", target=99.0, tick=0.1):
        ack = _valid_ack(sl_side=side)
        ack.update(fields)
        return hard_sl_ack_looks_valid(
            ack,
            expected_symbol="BTC/USDT",
            expected_sl_side=side,
            expected_amount=0.5,
            expected_stop_price=target,
            price_tick=tick,
        )

    def test_normalized_and_raw_trigger_fields_are_accepted(self):
        for fields in (
            {"triggerPrice": "99"},
            {"stopPrice": 99},
            {"info": {"reduceOnly": True, "triggerPrice": "99"}},
            {"info": {"reduceOnly": True, "stopPrice": "99"}},
            {
                "triggerPrice": None,
                "info": {"reduceOnly": True, "stopPrice": "99"},
            },
            {"triggerPrice": 99, "stopPrice": "99.0"},
        ):
            with self.subTest(fields=fields):
                self.assertEqual(self._validate(fields), (True, ""))

    def test_missing_trigger_never_uses_generic_price(self):
        self.assertEqual(
            self._validate({"price": 99}), (False, "HARD_SL_TRIGGER_MISSING")
        )

    def test_invalid_trigger_fails_even_with_another_valid_field(self):
        for value in ("bad", True, 0, -1, "NaN", "Infinity", "-Infinity"):
            with self.subTest(value=value):
                self.assertEqual(
                    self._validate({"triggerPrice": 99, "stopPrice": value}),
                    (False, "HARD_SL_TRIGGER_INVALID"),
                )

    def test_conflicting_fields_are_not_proof_even_within_one_tick(self):
        for fields in (
            {"triggerPrice": 99, "stopPrice": 99.01},
            {
                "triggerPrice": 99,
                "info": {"reduceOnly": True, "stopPrice": 98},
            },
        ):
            with self.subTest(fields=fields):
                self.assertEqual(
                    self._validate(fields), (False, "HARD_SL_TRIGGER_CONTRADICTORY")
                )

    def test_directional_price_tick_boundary(self):
        for side, target, trigger, expected in (
            ("sell", 99, 98.9, True),
            ("sell", 99, 98.899, False),
            ("buy", 101, 101.1, True),
            ("buy", 101, 101.101, False),
        ):
            with self.subTest(side=side, trigger=trigger):
                self.assertEqual(
                    self._validate({"stopPrice": trigger}, side, target),
                    (True, "") if expected else (False, "HARD_SL_TRIGGER_TOO_WEAK"),
                )

    def test_stronger_profitable_trailing_stops_are_accepted(self):
        self.assertEqual(self._validate({"stopPrice": 110}), (True, ""))
        self.assertEqual(self._validate({"stopPrice": 90}, "buy", 101), (True, ""))

    def test_invalid_expected_price_and_tick_fail_closed(self):
        for value in (None, True, 0, -1, "NaN", "Infinity", "bad"):
            with self.subTest(target=value):
                self.assertEqual(
                    self._validate({"stopPrice": 99}, target=value),
                    (False, "HARD_SL_EXPECTED_STOP_INVALID"),
                )
        for tick in (True, -1, "NaN", "Infinity", "bad", None):
            with self.subTest(tick=tick):
                self.assertEqual(
                    self._validate({"stopPrice": 99}, tick=tick),
                    (False, "HARD_SL_PRICE_TICK_INVALID"),
                )

    def test_no_tick_metadata_means_strict_price_comparison(self):
        self.assertEqual(self._validate({"stopPrice": 99}, tick=0), (True, ""))
        self.assertEqual(
            self._validate({"stopPrice": 98.999999}, tick=0),
            (False, "HARD_SL_TRIGGER_TOO_WEAK"),
        )

    def test_emergency_close_retains_structural_stops_without_trigger_proof(self):
        from unittest.mock import MagicMock

        from core.execution_service import ExecutionService

        service = MagicMock(spec=ExecutionService)
        service.fetch_open_orders.return_value = [
            dict(_valid_ack(), id="missing-trigger"),
            dict(_valid_ack(), id="weak-trigger", stopPrice=1),
            {"id": "entry", "type": "limit"},
        ]
        service._call_exchange_account.return_value = {"last": 0}
        ExecutionService._close_position_chase(service, "BTC/USDT", "BUY", 0.5)
        service.cancel_order.assert_called_once_with("BTC/USDT", "entry")


class HardSlTriggerAdequateMatrixTest(unittest.TestCase):
    """T1 Phase A: bounded, deterministic matrix for `hard_sl_trigger_adequate`.

    Direct public-interface calls: no network, no clock, no randomness. Each
    row pins the observable verdict (ok, reason) of the pure trigger-coverage
    rule shared by `_hard_sl_order_covers_trade`, the adoption classifier and
    the guardian amendment path.
    """

    _MATRIX = [
        # Adequate: exact level, one tick off, float noise, tighter (both sides).
        ("buy_exact_at_sl", {"stopPrice": 100.0}, "sell", 100.0, 0.1, (True, "")),
        (
            "buy_one_tick_below_is_adequate",
            {"stopPrice": 99.9},
            "sell",
            100.0,
            0.1,
            (True, ""),
        ),
        (
            "buy_one_tick_below_plus_repr_noise",
            {"stopPrice": 99.9 - 1e-12},
            "sell",
            100.0,
            0.1,
            (True, ""),
        ),
        (
            "buy_tighter_trailing_stop",
            {"stopPrice": 100.5},
            "sell",
            100.0,
            0.1,
            (True, ""),
        ),
        ("sell_exact_at_sl", {"stopPrice": 100.0}, "buy", 100.0, 0.1, (True, "")),
        (
            "sell_one_tick_above_is_adequate",
            {"stopPrice": 100.1},
            "buy",
            100.0,
            0.1,
            (True, ""),
        ),
        (
            "sell_one_tick_above_plus_repr_noise",
            {"stopPrice": 100.1 + 1e-12},
            "buy",
            100.0,
            0.1,
            (True, ""),
        ),
        (
            "sell_tighter_trailing_stop",
            {"stopPrice": 99.5},
            "buy",
            100.0,
            0.1,
            (True, ""),
        ),
        # Rejected: laxer than one tick, or a real distance disguised as noise.
        (
            "buy_one_tick_below_plus_real_distance",
            {"stopPrice": 99.9 - 1e-6},
            "sell",
            100.0,
            0.1,
            (False, "HARD_SL_TRIGGER_TOO_WEAK"),
        ),
        (
            "buy_laxer_beyond_one_tick",
            {"stopPrice": 99.5},
            "sell",
            100.0,
            0.1,
            (False, "HARD_SL_TRIGGER_TOO_WEAK"),
        ),
        (
            "sell_one_tick_above_plus_real_distance",
            {"stopPrice": 100.1 + 1e-6},
            "buy",
            100.0,
            0.1,
            (False, "HARD_SL_TRIGGER_TOO_WEAK"),
        ),
        (
            "sell_laxer_beyond_one_tick",
            {"stopPrice": 100.5},
            "buy",
            100.0,
            0.1,
            (False, "HARD_SL_TRIGGER_TOO_WEAK"),
        ),
        # Unknown tick metadata means a strict (fail-closed) comparison.
        (
            "strict_comparison_without_tick_metadata",
            {"stopPrice": 99.999999},
            "sell",
            100.0,
            0.0,
            (False, "HARD_SL_TRIGGER_TOO_WEAK"),
        ),
        (
            "exact_passes_without_tick_metadata",
            {"stopPrice": 100.0},
            "sell",
            100.0,
            0.0,
            (True, ""),
        ),
        # Rejected: unusable trigger data is never proof of coverage.
        (
            "missing_trigger_fields",
            {},
            "sell",
            100.0,
            0.1,
            (False, "HARD_SL_TRIGGER_MISSING"),
        ),
        (
            "generic_price_is_not_a_trigger",
            {"price": 100.0},
            "sell",
            100.0,
            0.1,
            (False, "HARD_SL_TRIGGER_MISSING"),
        ),
        (
            "zero_trigger",
            {"stopPrice": 0},
            "sell",
            100.0,
            0.1,
            (False, "HARD_SL_TRIGGER_INVALID"),
        ),
        (
            "negative_trigger",
            {"stopPrice": -100.0},
            "sell",
            100.0,
            0.1,
            (False, "HARD_SL_TRIGGER_INVALID"),
        ),
        (
            "nan_trigger",
            {"stopPrice": "NaN"},
            "sell",
            100.0,
            0.1,
            (False, "HARD_SL_TRIGGER_INVALID"),
        ),
        (
            "infinity_trigger",
            {"triggerPrice": "Infinity"},
            "sell",
            100.0,
            0.1,
            (False, "HARD_SL_TRIGGER_INVALID"),
        ),
        (
            "boolean_trigger",
            {"stopPrice": True},
            "sell",
            100.0,
            0.1,
            (False, "HARD_SL_TRIGGER_INVALID"),
        ),
        # All present trigger fields must agree exactly, even within one tick.
        (
            "contradictory_top_level_fields",
            {"triggerPrice": 100.0, "stopPrice": "100.01"},
            "sell",
            100.0,
            0.1,
            (False, "HARD_SL_TRIGGER_CONTRADICTORY"),
        ),
        (
            "contradictory_top_level_vs_info",
            {"triggerPrice": 100.0, "info": {"stopPrice": "99"}},
            "sell",
            100.0,
            0.1,
            (False, "HARD_SL_TRIGGER_CONTRADICTORY"),
        ),
        # Accepted sources: normalized top level and raw `info` are both read.
        (
            "top_level_triggerPrice",
            {"triggerPrice": "100.0"},
            "sell",
            100.0,
            0.1,
            (True, ""),
        ),
        ("top_level_stopPrice", {"stopPrice": 100}, "sell", 100.0, 0.1, (True, "")),
        (
            "info_triggerPrice",
            {"info": {"triggerPrice": "100"}},
            "sell",
            100.0,
            0.1,
            (True, ""),
        ),
        (
            "info_stopPrice",
            {"info": {"stopPrice": 100.0}},
            "sell",
            100.0,
            0.1,
            (True, ""),
        ),
        (
            "top_and_info_agree",
            {"triggerPrice": 100, "info": {"stopPrice": "100.0"}},
            "sell",
            100.0,
            0.1,
            (True, ""),
        ),
        # Unusable caller inputs fail closed before any comparison.
        (
            "invalid_target_none",
            {"stopPrice": 100.0},
            "sell",
            None,
            0.1,
            (False, "HARD_SL_EXPECTED_STOP_INVALID"),
        ),
        (
            "invalid_target_zero",
            {"stopPrice": 100.0},
            "sell",
            0,
            0.1,
            (False, "HARD_SL_EXPECTED_STOP_INVALID"),
        ),
        (
            "invalid_target_negative",
            {"stopPrice": 100.0},
            "sell",
            -100.0,
            0.1,
            (False, "HARD_SL_EXPECTED_STOP_INVALID"),
        ),
        (
            "invalid_target_nan",
            {"stopPrice": 100.0},
            "sell",
            "NaN",
            0.1,
            (False, "HARD_SL_EXPECTED_STOP_INVALID"),
        ),
        (
            "invalid_tick_negative",
            {"stopPrice": 99.9},
            "sell",
            100.0,
            -0.1,
            (False, "HARD_SL_PRICE_TICK_INVALID"),
        ),
        (
            "invalid_tick_bool",
            {"stopPrice": 99.9},
            "sell",
            100.0,
            True,
            (False, "HARD_SL_PRICE_TICK_INVALID"),
        ),
        (
            "invalid_tick_nan",
            {"stopPrice": 99.9},
            "sell",
            100.0,
            "NaN",
            (False, "HARD_SL_PRICE_TICK_INVALID"),
        ),
        (
            "invalid_side_empty",
            {"stopPrice": 100.0},
            "",
            100.0,
            0.1,
            (False, "HARD_SL_EXPECTED_SIDE_INVALID"),
        ),
        (
            "invalid_side_unknown",
            {"stopPrice": 100.0},
            "hold",
            100.0,
            0.1,
            (False, "HARD_SL_EXPECTED_SIDE_INVALID"),
        ),
        (
            "order_not_a_dict",
            None,
            "sell",
            100.0,
            0.1,
            (False, "HARD_SL_TRIGGER_MISSING"),
        ),
        (
            "string_tick_is_parsed",
            {"stopPrice": 99.9},
            "sell",
            100.0,
            "0.1",
            (True, ""),
        ),
    ]

    def test_trigger_coverage_matrix(self):
        for name, order, side, target, tick, expected in self._MATRIX:
            with self.subTest(case=name):
                self.assertEqual(
                    hard_sl_trigger_adequate(
                        order,
                        expected_sl_side=side,
                        expected_stop_price=target,
                        price_tick=tick,
                    ),
                    expected,
                )


class HardSlProtectiveCoverageMatrixTest(unittest.TestCase):
    """T1 Phase A: bounded, deterministic matrix for `hard_sl_protective_order`.

    The structural predicate used to RETAIN stops during emergency closing:
    only a reduce-only STOP_MARKET on the opposite side counts, regardless of
    trigger proof. `closePosition` and order identity are NOT part of the pure
    rule: a closePosition stop is still protective here, and a contradicting
    exchange id / clientOrderId stays structural-only at this level. The
    identity binding is the consumer's rule, pinned in Phase B
    (tests/test_adoption_guard_boundaries.py).
    """

    def _order(self, **kw):
        base = {
            "id": "sl-1",
            "clientOrderId": "COID-1",
            "type": "STOP_MARKET",
            "side": "sell",
            "reduceOnly": True,
            "amount": 1.0,
        }
        base.update(kw)
        return base

    def test_structural_coverage_matrix(self):
        buy = {"side": "BUY"}
        sell = {"side": "SELL"}
        rows = [
            ("buy_trade_requires_sell_stop", self._order(), buy, True),
            ("sell_trade_requires_buy_stop", self._order(side="buy"), sell, True),
            ("lowercase_trade_side", self._order(), {"side": "buy"}, True),
            ("same_side_as_buy_trade", self._order(side="buy"), buy, False),
            ("same_side_as_sell_trade", self._order(side="sell"), sell, False),
            (
                "stop_limit_is_not_protection",
                self._order(type="STOP_LIMIT"),
                buy,
                False,
            ),
            (
                "trailing_stop_market_is_not_protection",
                self._order(type="TRAILING_STOP_MARKET"),
                buy,
                False,
            ),
            ("plain_stop_is_not_protection", self._order(type="STOP"), buy, False),
            (
                "type_in_info_is_read",
                self._order(type=None, info={"type": "STOP_MARKET"}),
                buy,
                True,
            ),
            ("missing_type", self._order(type=None), buy, False),
            ("reduce_only_false", self._order(reduceOnly=False), buy, False),
            ("reduce_only_missing", self._order(reduceOnly=None), buy, False),
            ("reduce_only_string_true", self._order(reduceOnly="true"), buy, True),
            ("reduce_only_string_one", self._order(reduceOnly="1"), buy, True),
            ("reduce_only_string_false", self._order(reduceOnly="false"), buy, False),
            (
                "close_position_true_still_counts",
                self._order(closePosition=True),
                buy,
                True,
            ),
            ("missing_trade_side", self._order(), {}, False),
            ("unknown_trade_side", self._order(), {"side": "HOLD"}, False),
            (
                # Phase A matrix item: a known id/clientOrderId that
                # contradicts the trade's recorded identity stays ACCEPTED at
                # the pure structural level; only the consumer binds identity.
                "foreign_identity_is_still_structural",
                self._order(id="sl-foreign", clientOrderId="EXT-OTHER"),
                {
                    "side": "BUY",
                    "sl_exchange_order_id": "sl-own",
                    "sl_client_order_id": "SL_OWN",
                },
                True,
            ),
            ("order_not_a_dict", None, buy, False),
            ("trade_not_a_dict", self._order(), "trade", False),
        ]
        for name, order, trade, expected in rows:
            with self.subTest(case=name):
                self.assertEqual(hard_sl_protective_order(order, trade), expected)


class EmergencyCloseRetentionWithExplicitMarketPriceTest(unittest.TestCase):
    """T1: emergency closing retains every protective stop, never cancelling it.

    Deterministic fixture: an explicit ticker price (100.0) and amount (0.5), a
    faked chase (no clock-dependent outcome). Protective orders — covering,
    missing-trigger or weak-trigger alike — survive the emergency close;
    non-protective orders are the only ones cancelled.
    """

    def test_chase_at_explicit_price_retains_protective_stops(self):
        from unittest.mock import MagicMock, patch

        from core.execution_service import ExecutionService

        service = MagicMock(spec=ExecutionService)
        service.fetch_open_orders.return_value = [
            dict(_valid_ack(), id="sl-covering", stopPrice=99.0),
            dict(_valid_ack(), id="sl-missing-trigger"),
            dict(_valid_ack(), id="sl-weak-trigger", stopPrice=1),
            dict(_valid_ack(), id="sl-not-reduce-only", info={"reduceOnly": False}),
            dict(_valid_ack(), id="sl-wrong-side", side="buy"),
            {"id": "entry", "type": "limit", "side": "buy"},
        ]
        service._call_exchange_account.return_value = {"last": 100.0}
        chased = []

        def _chase(_service, symbol, exit_side, amount, price, params, label):
            chased.append((symbol, exit_side, amount, price))
            return {"exit_state": "FILLED", "id": "chase-1"}

        with patch(
            "core.execution_service._execute_chase_limit_steps", side_effect=_chase
        ):
            result = ExecutionService._close_position_chase(
                service, "BTC/USDT", "BUY", 0.5
            )
        cancelled = [call.args[1] for call in service.cancel_order.call_args_list]
        self.assertEqual(cancelled, ["sl-not-reduce-only", "sl-wrong-side", "entry"])
        for retained in ("sl-covering", "sl-missing-trigger", "sl-weak-trigger"):
            self.assertNotIn(retained, cancelled)
        self.assertEqual(chased, [("BTC/USDT", "sell", 0.5, 100.0)])
        self.assertEqual(result, {"exit_state": "FILLED", "id": "chase-1"})


if __name__ == "__main__":
    unittest.main()
