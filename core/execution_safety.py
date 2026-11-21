"""Validaciones defensivas de ACK de órdenes protectoras (HARD SL).

El exchange es la fuente de verdad para exposición real, pero la respuesta de
`create_order` puede cancelarse, rechazarse o llegar incompleta. Aceptarla sin
verificar deja una posición registrada como protegida cuando no lo está.

Estas funciones validan el ACK devuelto por `place_hard_sl` contra el contexto
esperado (símbolo, lado, cantidad y estado activo). Ante ambigüedad, el caller
debe aplicar fail-safe/HALT siguiendo el invariante "ante estado live ambiguo,
preferir HALT".

La estructura de una orden (tipo, lado, reduceOnly) no prueba cobertura: un
STOP_MARKET muy lejano tambien es estructuralmente valido. Cuando el caller
conoce el stop esperado, `hard_sl_trigger_adequate` exige ademas un precio de
disparo legible y no mas laxo que ese objetivo. `hard_sl_protective_order`
sigue siendo solo estructural: el cierre de emergencia lo usa para CONSERVAR
stops existentes y nunca debe cancelarlos por falta de prueba de nivel.
"""

from __future__ import annotations

import math
from typing import Any

# Omitted expected stop keeps the legacy structural-only ACK check. An explicit
# None is a caller asking for a trigger check with an unusable target.
_NO_TRIGGER_CHECK: Any = object()
_TRIGGER_FIELDS = ("triggerPrice", "stopPrice")


def _positive_finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) and parsed > 0 else None


def price_tick_for_symbol(exchange: Any, symbol: str) -> float:
    """Exchange price tick from already-loaded market metadata (no network).

    ``place_hard_sl`` rounds the trigger with ``price_to_precision``, so the
    accepted trigger can differ from the intended stop by up to one tick. Reads
    Binance's PRICE_FILTER ``tickSize``; falls back to CCXT ``precision.price``
    only in TICK_SIZE precision mode. Unknown metadata returns 0.0, which makes
    the trigger comparison strict (fail-closed), never looser.
    """
    markets = getattr(exchange, "markets", None)
    market = markets.get(symbol) if isinstance(markets, dict) else None
    if not isinstance(market, dict):
        return 0.0
    info = market.get("info")
    filters = info.get("filters") if isinstance(info, dict) else None
    for item in filters if isinstance(filters, list) else []:
        if isinstance(item, dict) and item.get("filterType") == "PRICE_FILTER":
            tick = _positive_finite(item.get("tickSize"))
            return tick if tick is not None else 0.0
    precision = market.get("precision")
    # CCXT TICK_SIZE precision mode == 4: precision.price is the tick itself.
    if getattr(exchange, "precisionMode", None) == 4 and isinstance(precision, dict):
        tick = _positive_finite(precision.get("price"))
        return tick if tick is not None else 0.0
    return 0.0


def hard_sl_trigger_adequate(
    order: Any,
    *,
    expected_sl_side: str,
    expected_stop_price: Any,
    price_tick: Any = 0.0,
) -> tuple[bool, str]:
    """Whether ``order``'s trigger protects at least as well as the target.

    Reads normalized and raw (``info``) ``triggerPrice``/``stopPrice``; never the
    generic ``price`` (a limit price is not a trigger). Every present value must
    be a finite positive number and all must agree exactly. A SELL stop protects
    a long, so its trigger may not sit more than one price tick BELOW the target;
    a BUY stop protects a short and may not sit more than one tick ABOVE it.
    Tighter (more protective) stops, including profitable trailing ones, pass.
    """
    target = _positive_finite(expected_stop_price)
    if target is None:
        return False, "HARD_SL_EXPECTED_STOP_INVALID"
    if price_tick is None or isinstance(price_tick, bool):
        return False, "HARD_SL_PRICE_TICK_INVALID"
    try:
        tick = float(price_tick)
    except (TypeError, ValueError):
        return False, "HARD_SL_PRICE_TICK_INVALID"
    if not math.isfinite(tick) or tick < 0:
        return False, "HARD_SL_PRICE_TICK_INVALID"
    if not isinstance(order, dict):
        return False, "HARD_SL_TRIGGER_MISSING"
    raw_info = order.get("info")
    info = raw_info if isinstance(raw_info, dict) else {}
    raw_values = [
        source.get(field)
        for source in (order, info)
        for field in _TRIGGER_FIELDS
        if source.get(field) is not None
    ]
    if not raw_values:
        return False, "HARD_SL_TRIGGER_MISSING"
    values = [_positive_finite(value) for value in raw_values]
    if any(value is None for value in values):
        return False, "HARD_SL_TRIGGER_INVALID"
    triggers = [value for value in values if value is not None]
    if max(triggers) != min(triggers):
        return False, "HARD_SL_TRIGGER_CONTRADICTORY"
    trigger = triggers[0]
    # Absorb only float representation noise, never a real price distance.
    slack = tick + 1e-12 * max(abs(target), 1.0)
    side = str(expected_sl_side or "").lower()
    if side == "sell":
        adequate = trigger >= target - slack
    elif side == "buy":
        adequate = trigger <= target + slack
    else:
        return False, "HARD_SL_EXPECTED_SIDE_INVALID"
    return (True, "") if adequate else (False, "HARD_SL_TRIGGER_TOO_WEAK")


def hard_sl_ack_looks_valid(
    sl_order: Any,
    *,
    expected_symbol: str,
    expected_sl_side: str,
    expected_amount: float,
    tolerance: float = 0.0001,
    expected_stop_price: Any = _NO_TRIGGER_CHECK,
    price_tick: Any = 0.0,
) -> tuple[bool, str]:
    """Valida que un ACK de HARD SL sea estructuralmente plausible.

    Devuelve (ok, reason). `ok=False` obliga al caller a tratar la posición
    como desprotegida (fail-safe close + HALT) y nunca a confiar en el ACK.
    Con `expected_stop_price` tambien exige un trigger adecuado
    (`hard_sl_trigger_adequate`); sin el, la validacion es solo estructural.
    """
    if not isinstance(sl_order, dict):
        return False, "HARD_SL_ACK_NOT_DICT"
    order_id = sl_order.get("id")
    if not order_id:
        return False, "HARD_SL_ACK_MISSING_ID"
    status = str(sl_order.get("status") or "").lower()
    if status not in {"open", "new"}:
        return False, f"HARD_SL_ACK_NOT_ACTIVE:{status or 'missing'}"
    if not sl_order.get("symbol"):
        return False, "HARD_SL_ACK_MISSING_SYMBOL"
    ack_symbol = str(sl_order.get("symbol"))
    if ack_symbol != expected_symbol:
        return False, f"HARD_SL_ACK_SYMBOL_MISMATCH:{ack_symbol}:{expected_symbol}"
    ack_side = str(sl_order.get("side") or "").lower()
    if not ack_side:
        return False, "HARD_SL_ACK_MISSING_SIDE"
    if ack_side != expected_sl_side.lower():
        return False, f"HARD_SL_ACK_SIDE_MISMATCH:{ack_side}:{expected_sl_side}"
    raw_info = sl_order.get("info")
    info = raw_info if isinstance(raw_info, dict) else {}
    order_type = str(sl_order.get("type") or info.get("type") or "").lower()
    if order_type.replace("-", "_") not in {"stop_market", "stopmarket"}:
        return False, f"HARD_SL_ACK_INVALID_TYPE:{order_type or 'missing'}"
    reduce_only_field = sl_order.get("reduceOnly", info.get("reduceOnly"))
    reduce_only = reduce_only_field is True or (
        isinstance(reduce_only_field, str) and reduce_only_field.lower() == "true"
    )
    if not reduce_only:
        return False, "HARD_SL_ACK_NOT_REDUCE_ONLY"
    ack_amount = sl_order.get("amount")
    if ack_amount is None:
        ack_amount = sl_order.get("filled")
    if ack_amount is None or isinstance(ack_amount, bool):
        return False, "HARD_SL_ACK_AMOUNT_UNPARSEABLE"
    try:
        parsed_amount = float(ack_amount)
        parsed_expected = float(expected_amount)
        if not math.isfinite(parsed_amount) or parsed_amount <= 0:
            return False, "HARD_SL_ACK_AMOUNT_UNPARSEABLE"
        if not math.isfinite(parsed_expected) or parsed_expected <= 0:
            return False, "HARD_SL_EXPECTED_AMOUNT_INVALID"
        diff = abs(parsed_amount - parsed_expected)
        if diff / abs(parsed_expected) > tolerance:
            return False, f"HARD_SL_ACK_AMOUNT_MISMATCH:{ack_amount}:{expected_amount}"
    except (TypeError, ValueError):
        return False, "HARD_SL_ACK_AMOUNT_UNPARSEABLE"
    if expected_stop_price is _NO_TRIGGER_CHECK:
        return True, ""
    return hard_sl_trigger_adequate(
        sl_order,
        expected_sl_side=expected_sl_side,
        expected_stop_price=expected_stop_price,
        price_tick=price_tick,
    )


def sl_side_for_trade_side(trade_side: str) -> str:
    """Lado del STOP_MARKET: cerrar un BUY requiere SELL, y viceversa."""
    return "sell" if str(trade_side).lower() == "buy" else "buy"


def _order_type(order: dict) -> str:
    raw = order.get("type")
    if not raw and isinstance(order.get("info"), dict):
        raw = order.get("info", {}).get("type")
    return str(raw or "").lower().replace("-", "_")


def _reduce_only(order: dict) -> bool:
    raw = order.get("reduceOnly")
    if raw is None and isinstance(order.get("info"), dict):
        raw = order.get("info", {}).get("reduceOnly")
    if isinstance(raw, bool):
        return raw
    return str(raw).lower() in {"true", "1", "yes"}


def hard_sl_protective_order(order: dict, trade: dict) -> bool:
    """Whether an open exchange order is a real HARD SL for ``trade``.

    Only a reduce-only STOP_MARKET on the opposite side counts. A STOP_LIMIT (or
    any other type) is NOT protection: its limit can be skipped in a gap. Shared
    by every adoption/verification path so none of them accepts a weaker order.
    """
    if not isinstance(order, dict) or not isinstance(trade, dict):
        return False
    if _order_type(order) not in {"stop_market", "stopmarket"}:
        return False
    if not _reduce_only(order):
        return False
    order_side = str(order.get("side") or "").upper()
    trade_side = str(trade.get("side") or "").upper()
    if trade_side == "BUY":
        return order_side == "SELL"
    if trade_side == "SELL":
        return order_side == "BUY"
    return False
