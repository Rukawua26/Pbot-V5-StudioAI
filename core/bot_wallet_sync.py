from datetime import UTC, datetime

from config import Config
from core.execution_safety import (
    hard_sl_ack_looks_valid,
    hard_sl_trigger_adequate,
    price_tick_for_symbol,
    sl_side_for_trade_side,
)
from core.execution_telemetry import append_execution_event
from core.reconciliation import (
    adoption_over_budget,
    adoption_risk_budget_details,
    adoption_stop_trigger,
    cancel_superseded_adoption_stops,
    classify_adoption_stops,
    generate_child_client_order_id,
    generate_order_ids,
    halt_adoption_risk_budget,
    most_protective_verified_stop,
    plan_adoption_stop,
    reference_price_from_position,
)
from core.symbol_utils import normalize_position_symbol
from core.time_utils import monotonic_now, parse_datetime_utc, utc_now
from core.trade_helpers import _emergency_market_close
from core.trade_keys import find_trade_key, make_trade_key, normalize_trade_side
from tools.notifier import send_telegram_msg

_OPEN_ENTRY_ORDER_LOOKUP_FAILED = object()
_HARD_SL_ORDER_LOOKUP_FAILED = object()
_ADOPTION_WINDOW_CLOSED = object()
# An order the exchange no longer keeps: an orphan that is already out of the
# book is resolved, not an unverifiable identity (R3-orphan-terminal-status-halt).
_TERMINAL_ORDER_STATUSES = frozenset(
    {"canceled", "cancelled", "expired", "filled", "closed"}
)
# Default freshness window for the live ticker reference when the config value
# is missing or non-numeric: one constant shared by the getattr fallback and
# the exception handler (T8/R2-003).
_WS_TICKER_MAX_AGE_DEFAULT_SECONDS = 15.0
# Bound for the per-symbol ticker degradation latch: crossing it clears the
# set so a long multi-symbol outage cannot grow it without bound (T8/R4-001).
_TICKER_DEGRADED_SYMBOLS_MAX = 1000


def _bool_reduce_only(order: dict) -> bool:
    info = order.get("info") or {}
    raw = info.get("reduceOnly", order.get("reduceOnly", False))
    if isinstance(raw, bool):
        return raw
    return str(raw).lower() in {"true", "1", "yes"}


def _order_amount(order: dict) -> float:
    info = order.get("info") or {}
    for key in ("amount", "origQty", "quantity", "qty"):
        value = order.get(key, info.get(key))
        if value is not None:
            try:
                return abs(float(value or 0.0))
            except (TypeError, ValueError):
                return 0.0
    return 0.0


def _order_client_id(order: dict) -> str:
    info = order.get("info") or {}
    return str(order.get("clientOrderId") or info.get("clientOrderId") or "")


def _is_protective_stop_for_trade(order: dict, trade: dict) -> bool:
    # Delegate to the shared validator: only a reduce-only STOP_MARKET counts.
    from core.execution_safety import hard_sl_protective_order

    return hard_sl_protective_order(order, trade)


def _price_tick(bot, symbol: str) -> float:
    return price_tick_for_symbol(getattr(bot.execution, "exchange", None), symbol)


def _hard_sl_order_covers_trade(
    order: dict, trade: dict, info: dict | None = None, price_tick: float = 0.0
) -> bool:
    if not _is_protective_stop_for_trade(order, trade):
        return False
    # Structure alone is not coverage: a far-away stop is still a STOP_MARKET.
    # The trigger must be readable and no laxer than the trade's intended SL.
    trigger_ok, _ = hard_sl_trigger_adequate(
        order,
        expected_sl_side=sl_side_for_trade_side(str(trade.get("side") or "")),
        expected_stop_price=trade.get("sl"),
        price_tick=price_tick,
    )
    if not trigger_ok:
        return False

    order_id = str(order.get("id") or "")
    known_order_id = str(trade.get("sl_exchange_order_id") or "")
    if known_order_id and order_id and order_id != known_order_id:
        return False

    known_client_id = str(trade.get("sl_client_order_id") or "")
    if (
        known_client_id
        and _order_client_id(order)
        and _order_client_id(order) != known_client_id
    ):
        return False

    order_info = order.get("info") or {}
    close_position_raw = order.get(
        "closePosition", order_info.get("closePosition", False)
    )
    close_position = str(close_position_raw).lower() in {"true", "1", "yes"}
    if close_position:
        return True

    trade_amount = float((info or {}).get("amount") or trade.get("amount") or 0.0)
    if trade_amount <= 0:
        return False
    return _order_amount(order) >= trade_amount * 0.999


def _find_existing_hard_sl_order(bot, symbol: str, trade: dict):
    fetch_open_orders = getattr(bot.execution, "fetch_open_orders", None)
    if not callable(fetch_open_orders):
        return None
    try:
        open_orders = fetch_open_orders(symbol) or []
        orders_iter = open_orders if isinstance(open_orders, (list, tuple)) else []
        tick = _price_tick(bot, symbol)
        for order in orders_iter:
            if _hard_sl_order_covers_trade(order, trade, price_tick=tick):
                return order
    except Exception as error:
        bot.log(f"⚠️ No se pudo inspeccionar open orders de {symbol} para SL: {error}")
        return _HARD_SL_ORDER_LOOKUP_FAILED
    return None


def _find_verified_hard_sl_order(bot, symbol: str, trade: dict, info: dict):
    if Config.PAPER_MODE or trade.get("is_shadow", False):
        return None
    fetch_open_orders = getattr(bot.execution, "fetch_open_orders", None)
    if not callable(fetch_open_orders):
        return None
    try:
        open_orders = fetch_open_orders(symbol) or []
    except Exception as error:
        bot.is_paused = True
        bot.integrity_lock_active = True
        setattr(bot, "halt_system_active", True)
        with bot.db_lock:
            bot.brain.save_error_snapshot(
                symbol, "SL_VERIFY_FAILED_HALT", {"error": str(error)}
            )
        bot.log(
            f"🛑 SL_VERIFY_FAILED_HALT {symbol}: {error}. No se pudo verificar HARD SL."
        )
        append_execution_event(
            bot,
            "SL_VERIFY_FAILED_HALT",
            {"symbol": symbol, "error": str(error)},
        )
        return "HALT"
    orders_iter = open_orders if isinstance(open_orders, (list, tuple)) else []
    tick = _price_tick(bot, symbol)
    for order in orders_iter:
        if _hard_sl_order_covers_trade(order, trade, info, price_tick=tick):
            return order
    return None


def _halt_ambiguous_hard_sl_visibility(bot, symbol: str, trade: dict) -> None:
    trade["status"] = "HARD_SL_VISIBILITY_AMBIGUOUS"
    with bot.db_lock:
        bot.brain.save_active_trade_state(str(trade.get("trade_key") or symbol), trade)
    _halt_wallet_sync(
        bot,
        "HARD_SL_VISIBILITY_AMBIGUOUS",
        {"symbol": symbol, "sl_exchange_order_id": trade.get("sl_exchange_order_id")},
    )


def _is_immediate_trigger_rejection(error_text: str) -> bool:
    msg = str(error_text or "").lower()
    return (
        "trigger immediately" in msg
        or "would immediately trigger" in msg
        or "order would trigger" in msg
        or "-2021" in msg
    )


def _exchange_position_is_flat(bot, symbol: str) -> bool:
    fetch_positions = getattr(getattr(bot, "execution", None), "fetch_positions", None)
    if not callable(fetch_positions):
        return False
    positions = fetch_positions() or []
    for pos in positions:
        if not isinstance(pos, dict):
            continue
        if normalize_position_symbol(pos.get("symbol", "")) != symbol:
            continue
        amount = pos.get("contracts")
        if amount is None:
            amount = (pos.get("info") or {}).get("positionAmt", 0)
        if abs(float(amount or 0.0)) > 0.0:
            return False
    return True


def _halt_wallet_sync(bot, reason: str, details: dict | None = None) -> None:
    bot.is_paused = True
    bot.integrity_lock_active = True
    setattr(bot, "halt_system_active", True)
    payload = dict(details or {})
    payload["reason"] = reason
    with bot.db_lock:
        bot.brain.save_error_snapshot("SYSTEM", "WALLET_SYNC_HALT", payload)
    append_execution_event(bot, "WALLET_SYNC_HALT", payload)
    bot.log(f"🛑 WALLET_SYNC_HALT: {reason}")


def _emergency_market_close_unprotected(
    bot, symbol: str, trade: dict, amount: float, sl_error: str
):
    side = str(trade.get("side") or "BUY")
    _emergency_market_close(
        bot=bot,
        symbol=symbol,
        side=side,
        amount=amount,
        verify_flat=True,
        persist_state=True,
        halt_on_failure=True,
        trade=trade,
        sl_error=sl_error,
        append_event_fn=append_execution_event,
        send_telegram_fn=send_telegram_msg,
    )


def _repair_sl_client_order_id(seed: str, repair_count: int) -> str:
    # The count goes into the hashed seed: the leg prefix is truncated to 6 chars.
    return generate_child_client_order_id(f"{seed}|{repair_count}", "SLR")


def _stale_sl_in_book(bot, symbol: str, stale_id: str):
    """True/False when known; _HARD_SL_ORDER_LOOKUP_FAILED when unverifiable."""
    fetch = getattr(bot.execution, "fetch_open_orders", None)
    if not stale_id or not callable(fetch):
        return False
    try:
        open_orders = fetch(symbol) or []
    except Exception as error:
        bot.log(f"⚠️ No se pudo inspeccionar SL previo {stale_id} de {symbol}: {error}")
        return _HARD_SL_ORDER_LOOKUP_FAILED
    return any(
        isinstance(o, dict) and str(o.get("id")) == stale_id
        for o in (open_orders if isinstance(open_orders, (list, tuple)) else [])
    )


def _cancel_stale_sl(bot, symbol: str, stale_id: str, new_id) -> None:
    """Cancel the superseded SL only after its replacement is confirmed.

    A failed cancel leaves an extra reduce-only stop, which cannot add exposure;
    it is reported for manual cleanup instead of halting.
    """
    if not stale_id or str(new_id or "") == stale_id:
        return
    cancel = getattr(bot.execution, "cancel_order", None)
    if not callable(cancel):
        return
    try:
        cancel(symbol, stale_id)
    except Exception as cancel_error:
        bot.log(
            f"⚠️ No se pudo cancelar SL insuficiente {stale_id} de {symbol}: {cancel_error}"
        )
        append_execution_event(
            bot,
            "HARD_SL_STALE_CANCEL_FAILED",
            {
                "symbol": symbol,
                "stale_sl_id": stale_id,
                "error": str(cancel_error)[:180],
            },
        )


def _provable_orphan_client_id(trade: dict, order) -> str:
    """The recorded coid is returned ONLY on an exact exchange-id match.

    Provenance is never read from the exchange order itself: canceling by a
    coid taken from the book could hit a manual stop the bot never placed.
    The recorded coid counts only when the recorded exchange id is that exact
    order, and it outranks the pending repair reservation, which may never
    have reached the exchange (R1-own-coid-invariant, R1/R3-coid-precedence).
    Otherwise the pending repair reservation is returned: it is a weaker
    claim - intent this bot may never have placed - and the caller must
    treat it as such, never as proof that ``order`` is this bot's own.
    """
    order_id = str((order or {}).get("id") or "")
    recorded_id = str(trade.get("sl_exchange_order_id") or "")
    if order_id and recorded_id and recorded_id == order_id:
        recorded_coid = str(trade.get("sl_client_order_id") or "")
        if recorded_coid:
            return recorded_coid
    return str(trade.get("sl_repair_pending_client_order_id") or "")


def _ticker_reference_degraded(bot, symbol: str) -> bool:
    """Latch the per-symbol degradation transition; True only on entry.

    The degradation line must be a state transition, not a per-call print
    (T8/R3-log-repeat, R1-degradation-log-race): True exactly once when
    ``symbol`` enters the degraded state, False while it stays degraded. A
    fresh price re-arms the latch via ``_ticker_reference_recovered``. The
    set is cleared when it reaches the bounded size, so a long multi-symbol
    outage cannot grow it without bound (T8/R4-001). Callers hold
    ``bot.price_lock`` while calling this.
    """
    degraded = getattr(bot, "ticker_reference_degraded_symbols", None)
    if not isinstance(degraded, set):
        degraded = set()
        setattr(bot, "ticker_reference_degraded_symbols", degraded)
    if symbol in degraded:
        return False
    if len(degraded) >= _TICKER_DEGRADED_SYMBOLS_MAX:
        degraded.clear()
    degraded.add(symbol)
    return True


def _ticker_reference_recovered(bot, symbol: str) -> None:
    """Re-arm the per-symbol degradation latch: a fresh price was found."""
    degraded = getattr(bot, "ticker_reference_degraded_symbols", None)
    if isinstance(degraded, set):
        degraded.discard(symbol)


def _trigger_reference_price(bot, symbol: str, position) -> float | None:
    """Last traded price a STOP_MARKET triggers on, else the position mark.

    The exchange triggers a STOP_MARKET on the last price, so judging a derived
    stop as crossed against markPrice rejects stops the exchange would honour
    (R1-markprice-not-exchange-trigger-reference). The live ticker stream
    already carries that last price; a stale entry is not a reference, so it
    falls back to the mark price present in the fetched payload. The fallback
    is latched per symbol: one line on entering the degraded state, silent
    while it stays degraded, re-armed when a fresh price is found again.
    """
    mark = reference_price_from_position(position)
    lock = getattr(bot, "price_lock", None)
    if lock is None:
        return mark
    # An explicit 0 window means "nothing is fresh"; only a missing or
    # non-numeric value falls back to the default (R3-002).
    try:
        max_age = float(
            getattr(
                Config,
                "WS_TICKER_MAX_AGE_SECONDS",
                _WS_TICKER_MAX_AGE_DEFAULT_SECONDS,
            )
        )
    except (TypeError, ValueError):
        max_age = _WS_TICKER_MAX_AGE_DEFAULT_SECONDS
    # Unified perpetual symbols look like "BTC/USDT:USDT": try the symbol as
    # given and its slash-stripped form, plus both with any settlement suffix
    # after ":" stripped, or the plain slash-stripped form matches nothing
    # (R3-001/R4-liveprice-key-coverage).
    raw_symbol = str(symbol or "")
    base_symbol = raw_symbol.split(":", 1)[0]
    keys = []
    for candidate in (
        raw_symbol,
        raw_symbol.replace("/", ""),
        base_symbol,
        base_symbol.replace("/", ""),
    ):
        if candidate and candidate not in keys:
            keys.append(candidate)
    # Keys that dropped the settlement suffix of a settlement-suffixed symbol:
    # a fresh hit there is a cross-instrument (spot) reference and must be
    # observable (T8/R1-crossmarket-ticker-fallback).
    settlement_stripped_keys = (
        frozenset((base_symbol, base_symbol.replace("/", "")))
        if ":" in raw_symbol
        else frozenset()
    )
    fresh_price = None
    fresh_key = ""
    degraded_entered = False
    with lock:
        prices = getattr(bot, "live_prices", None) or {}
        stamps = getattr(bot, "live_prices_ts", None) or {}
        # An explicit zero or negative freshness window means "nothing is
        # fresh", enforced BEFORE any freshness comparison so an age of
        # exactly 0.0 is not accepted either (T8/R2-001).
        if max_age <= 0:
            if prices:
                degraded_entered = _ticker_reference_degraded(bot, symbol)
        else:
            for key in keys:
                try:
                    price = float(prices.get(key) or 0.0)
                    stamp = float(stamps.get(key) or 0.0)
                except (TypeError, ValueError):
                    continue
                # Only 0.0 <= age <= max_age is fresh: a stamp ahead of the
                # monotonic clock (age below zero, e.g. written with a wall
                # clock) is untrusted and fails closed (R4-stamp-clock-assumption).
                age = monotonic_now() - stamp
                if price > 0 and stamp > 0 and 0.0 <= age <= max_age:
                    fresh_price, fresh_key = price, key
                    # Re-arm the latch: this symbol found a fresh price.
                    _ticker_reference_recovered(bot, symbol)
                    break
            if fresh_price is None and prices:
                # The map is populated but nothing matched or survived the
                # freshness window: latch the degradation state transition.
                degraded_entered = _ticker_reference_degraded(bot, symbol)
    if fresh_price is not None:
        if fresh_key in settlement_stripped_keys:
            bot.log(
                f"⚠️ {symbol}: precio fresco tomado de la clave {fresh_key} "
                "(sufijo de settlement descartado); posible referencia "
                "cross-instrumento."
            )
        return fresh_price
    if degraded_entered:
        # Latched to the state transition: once per symbol when it enters the
        # degraded state, silent while it stays degraded, re-armed when a
        # fresh price is found again (T8/R3-log-repeat, R4-001).
        bot.log(
            f"⚠️ {symbol}: sin precio fresco del ticker "
            f"({', '.join(keys)}); se usa el precio mark como referencia."
        )
    return mark


def _reconcile_orphan_stop_after_close(
    bot, symbol: str, order, client_order_id: str, what: str
) -> None:
    """Reconcile a protective stop left without an owner by a completed close.

    The close cancels only the orders it knows; a stop whose identity was never
    recorded (in flight during the close, or found in the book for a pending
    repair) survives as a live reduce-only order with no owner. Never cancel
    arbitrary stops and never retry placement: read the exchange exposure
    first, then identify the EXACT order by the clientOrderId this bot sent
    and cancel only that order; anything ambiguous HALTs and records the
    identity for manual reconciliation (R3-orphan-inflight-stop).
    """
    order_id = str((order or {}).get("id") or "")
    coid = str(client_order_id or "")
    details = {"symbol": symbol, "order_id": order_id, "client_order_id": coid}
    if not order_id and not coid:
        # Nothing attributable was accepted: a reduce-only remnant cannot add
        # exposure, and the next sync's orphan purge inspects the book.
        bot.log(
            f"↩️ {symbol}: {what} no dejó identidad verificable; nada que reconciliar."
        )
        return
    try:
        flat = _exchange_position_is_flat(bot, symbol)
    except Exception as error:
        details["error"] = str(error)[:180]
        _halt_wallet_sync(bot, "ORPHAN_INFLIGHT_STOP_EXPOSURE_UNKNOWN", details)
        return
    if not flat:
        # The local row is gone but the exchange still reports exposure: the
        # orphan may or may not belong to it. Fail closed instead of cancelling
        # protection blindly.
        _halt_wallet_sync(bot, "ORPHAN_INFLIGHT_STOP_EXPOSURE_STILL_OPEN", details)
        return
    fetch_by_coid = getattr(bot.execution, "fetch_order_by_client_id", None)
    if not coid or not callable(fetch_by_coid):
        _halt_wallet_sync(bot, "ORPHAN_INFLIGHT_STOP_IDENTITY_UNVERIFIED", details)
        return
    try:
        fetched = fetch_by_coid(symbol, coid)
    except Exception as error:
        details["error"] = str(error)[:180]
        _halt_wallet_sync(bot, "ORPHAN_INFLIGHT_STOP_LOOKUP_FAILED", details)
        return
    if not isinstance(fetched, dict) or not fetched:
        bot.log(
            f"↩️ {symbol}: el exchange no retuvo ninguna orden de {what} "
            f"(clientOrderId {coid}); sin huérfano que reconciliar."
        )
        return
    fetched_id = str(fetched.get("id") or "")
    status = str(fetched.get("status") or "").lower()
    if (
        not fetched_id
        or _order_client_id(fetched) != coid
        or (order_id and fetched_id != order_id)
    ):
        # R2-001: without a fetched id there is nothing to cancel; a ticket
        # that matches the coid but names no order stays unverifiable.
        details["fetched_id"] = fetched_id
        details["fetched_status"] = status
        _halt_wallet_sync(bot, "ORPHAN_INFLIGHT_STOP_IDENTITY_UNVERIFIED", details)
        return
    if status in _TERMINAL_ORDER_STATUSES:
        # The exact order is already out of the book (cancelled by the close,
        # filled or expired): resolved, not an unverifiable identity.
        append_execution_event(
            bot,
            "ORPHAN_INFLIGHT_STOP_ALREADY_TERMINAL",
            dict(details, fetched_id=fetched_id, status=status),
        )
        bot.log(
            f"↩️ {symbol}: el stop {fetched_id} de {what} ya estaba {status}; "
            "sin huérfano que cancelar."
        )
        return
    cancel = getattr(bot.execution, "cancel_order", None)
    if not callable(cancel):
        _halt_wallet_sync(bot, "ORPHAN_INFLIGHT_STOP_IDENTITY_UNVERIFIED", details)
        return
    try:
        cancel(symbol, fetched_id)
    except Exception as error:
        details["error"] = str(error)[:180]
        _halt_wallet_sync(bot, "ORPHAN_INFLIGHT_STOP_CANCEL_FAILED", details)
        return
    append_execution_event(
        bot,
        "ORPHAN_INFLIGHT_STOP_CANCELLED",
        dict(details, status=status),
    )
    bot.log(
        f"↩️ {symbol}: stop huérfano {fetched_id} cancelado tras el cierre "
        f"({what}); identidad verificada por clientOrderId {coid}."
    )


def _save_post_place_sl_if_window_open(
    bot,
    trade_key: str,
    symbol: str,
    trade: dict,
    sl_order_id,
    require_open: bool = False,
) -> bool:
    """Persist a placed HARD SL identity under ONE ascending lock pair.

    The identity check and the write share a single ``bot.lock`` acquisition,
    with ``bot.db_lock`` nested inside it (ascending order) and no network call
    in either lock. Checking the window outside the lock leaves a CPU-only gap
    where a ``close_trade`` deleting the row still gets the trade re-saved as
    OPEN while ``active_trades`` no longer holds it (next sync:
    LOCAL_TRADE_MISSING_BUT_PROTECTION_EXISTS).

    ``require_open`` belongs to the adoption window, whose captured record must
    still be OPEN; the shared repair path may legitimately persist from
    ``HARD_SL_UNPROTECTED`` after a successful retry, where identity alone
    already excludes a closed (deleted) trade.
    """
    with bot.lock:
        if not _adoption_window_open(bot, trade_key, trade, require_open=require_open):
            bot.log(
                f"↩️ {symbol}: trade cerrado durante la colocación del HARD SL "
                f"({sl_order_id}); no se re-escribe el registro."
            )
            return False
        trade["status"] = "OPEN"
        with bot.db_lock:
            bot.brain.save_active_trade_state(trade_key, trade)
    return True


def _persist_live_trade(
    bot,
    trade_key: str,
    symbol: str,
    trade: dict,
    mutate,
    what: str,
    require_open: bool = False,
) -> bool:
    """Check the live record, mutate it and save it in ONE ascending lock pair.

    Same pattern as ``_save_post_place_sl_if_window_open``: the identity (and,
    for the adoption window, OPEN) check, the mutation and the save share a
    single ``bot.lock`` acquisition with ``bot.db_lock`` nested inside it, and
    no network call runs in either lock. ``mutate`` runs only after the check,
    so a status already moved by a close is never overwritten, and a pop that
    lands before the check skips the write instead of re-saving the deleted row
    as OPEN.
    """
    with bot.lock:
        if not _adoption_window_open(bot, trade_key, trade, require_open=require_open):
            # Name the observed skip cause (R2-001/R3-skip-log-conflates-causes):
            # a deleted/replaced record is not the same as a status moved by a
            # close, and conflating them hides which guard actually fired.
            if bot.active_trades.get(trade_key) is not trade:
                cause = "el registro ya no es el capturado (cerrado o reemplazado)"
            else:
                cause = f"el estado ya no es OPEN ({trade.get('status')})"
            bot.log(f"↩️ {symbol}: no se guarda {what}: {cause}.")
            return False
        mutate()
        with bot.db_lock:
            bot.brain.save_active_trade_state(trade_key, trade)
    return True


def _ensure_hard_sl_attached(
    bot,
    symbol: str,
    trade: dict,
    info: dict,
    guard=None,
    trade_key=None,
    fallback=None,
):
    """Attach or repair the HARD SL, re-validating optional caller boundaries.

    ``fallback`` (adoption only) is a mutable outcome dict: ``{"stop": order}``
    carries an independently verified full-coverage stop already in the book.
    If the replacement is rejected or its ACK is not valid, that stop is
    recorded as the protection (``fallback["retained"]`` becomes True) instead
    of reaching the emergency close; it is never cancelled. On a validated
    full-coverage outcome (placed ACK or verified existing stop) the dict gains
    ``coverage_verified`` so the caller reports verified protection.

    ``guard(boundary) -> bool`` is supplied by the adoption path: it re-checks the
    adoption window before every network call and every write, so a trade closed
    meanwhile is never protected, cancelled or re-saved. ``trade_key`` is the
    ``active_trades`` key of this trade, used by the post-place save to re-check
    the same identity under ``bot.lock``.
    """

    def _window(boundary: str) -> bool:
        return guard is None or guard(boundary)

    if trade.get("is_shadow") or Config.PAPER_MODE:
        return False
    live_key = str(trade_key or trade.get("trade_key") or symbol)
    stale_id = ""
    stale_in_book = False
    pending_coid = str(trade.get("sl_repair_pending_client_order_id") or "")
    if trade.get("sl_exchange_order_id"):
        if not _window("antes de verificar el SL registrado"):
            return False
        verified_sl = _find_verified_hard_sl_order(bot, symbol, trade, info)
        if verified_sl and verified_sl != "HALT":
            return False
        if verified_sl == "HALT":
            bot.log(
                f"🛑 HARD_SL_VERIFICATION_HALTED {symbol}: wallet sync aborted due to verification failure"
            )
            return False
        # The recorded SL no longer covers the position (or is gone). Repair it by
        # placing a fresh SL for the full amount FIRST; the stale one stays in the
        # book (partial protection) until the replacement is confirmed.
        stale_id = str(trade.get("sl_exchange_order_id") or "")
        if not _window("antes de comprobar el SL previo en el libro"):
            return False
        stale_in_book = _stale_sl_in_book(bot, symbol, stale_id)
        if stale_in_book is _HARD_SL_ORDER_LOOKUP_FAILED:
            # Unknown book state: keep the recorded SL and halt instead of
            # placing an order that could reuse the stale clientOrderId.
            _halt_wallet_sync(
                bot,
                "HARD_SL_OPEN_ORDERS_LOOKUP_FAILED",
                {"symbol": symbol, "stale_sl_id": stale_id},
            )
            return False
        if stale_in_book and not pending_coid:
            # Reserve one identity until confirmation, including across ambiguous
            # ACKs/restarts. The counter counts completed repairs, not attempts.
            repair_count = int(trade.get("sl_repair_count") or 0) + 1
            seed = str(trade.get("entry_client_order_id") or stale_id)
            if not _window("antes de reservar el clientOrderId de reparación"):
                return False
            pending_coid = _repair_sl_client_order_id(seed, repair_count)

            def _reserve_repair_coid():
                trade["sl_repair_pending_client_order_id"] = pending_coid

            if not _persist_live_trade(
                bot,
                live_key,
                symbol,
                trade,
                _reserve_repair_coid,
                "la reserva del clientOrderId de reparación",
                require_open=guard is not None,
            ):
                return False
        bot.log(
            f"🔧 HARD_SL_REPAIR {symbol}: SL previo {stale_id or 'N/A'} no cubre; "
            "intentando colocar uno nuevo."
        )

    # Search the replacement identity without disturbing the stale order's
    # coherent exchange/client identity, which remains useful on every failure.
    lookup_trade = dict(trade)
    if stale_id or pending_coid:
        lookup_trade["sl_exchange_order_id"] = None
    if pending_coid:
        lookup_trade["sl_client_order_id"] = pending_coid
    if not _window("antes de buscar el SL de reemplazo"):
        return False
    existing_sl = _find_existing_hard_sl_order(bot, symbol, lookup_trade)
    if existing_sl is _HARD_SL_ORDER_LOOKUP_FAILED:
        _halt_wallet_sync(
            bot,
            "HARD_SL_OPEN_ORDERS_LOOKUP_FAILED",
            {"symbol": symbol},
        )
        return False
    if existing_sl:
        if not _window("antes de adoptar el SL existente"):
            return False

        def _record_existing_sl():
            trade["sl_exchange_order_id"] = existing_sl.get("id")
            if pending_coid:
                trade["sl_client_order_id"] = pending_coid
                trade["sl_repair_count"] = int(trade.get("sl_repair_count") or 0) + 1
                trade.pop("sl_repair_pending_client_order_id", None)
            trade["hard_sl_attach_fail_count"] = 0
            trade["status"] = "OPEN"

        # Persist first (atomic with the live-record check); the superseded stop
        # is cancelled only for a trade that is still live, like the post-place path.
        if not _persist_live_trade(
            bot,
            live_key,
            symbol,
            trade,
            _record_existing_sl,
            "el SL existente",
            require_open=guard is not None,
        ):
            # The close landed before the existing stop could be recorded: it
            # stays in the book unowned (R1-001). Reconcile the exact identity:
            # only a coid this bot provably sent is usable (R1-own-coid-invariant),
            # and a recorded coid outranks the pending reservation.
            _reconcile_orphan_stop_after_close(
                bot,
                symbol,
                existing_sl,
                _provable_orphan_client_id(trade, existing_sl),
                "el SL existente detectado tras el cierre",
            )
            return False
        if stale_in_book:
            _cancel_stale_sl(bot, symbol, stale_id, existing_sl.get("id"))
        bot.log(f"🛡️ SL existente detectado para {symbol}: {existing_sl.get('id')}")
        if fallback is not None:
            # ``_find_existing_hard_sl_order`` verified full coverage (protective
            # type, adequate trigger, whole position) before this branch.
            fallback["coverage_verified"] = True
        return False

    sl_price = float(trade.get("sl") or 0.0)
    if sl_price <= 0:
        entry = float(trade.get("entry") or info.get("entry") or 0.0)
        side = str(trade.get("side") or info.get("side") or "BUY")
        sl_price = entry * (0.995 if side == "BUY" else 1.005)
        trade["sl"] = sl_price

    amount = float(info.get("amount") or trade.get("amount") or 0.0)
    if amount <= 0:
        return False

    entry_coid = str(trade.get("entry_client_order_id") or "")
    sl_coid = pending_coid or str(trade.get("sl_client_order_id") or "")
    if not sl_coid and entry_coid:
        sl_coid = generate_child_client_order_id(entry_coid, "SL")
        trade["sl_client_order_id"] = sl_coid

    sl_side_str = str(trade.get("side") or info.get("side") or "BUY")
    hedge_position_side = (
        ("LONG" if sl_side_str.upper() == "BUY" else "SHORT")
        if bool(getattr(bot, "is_hedge_mode", False))
        else None
    )
    if not _window("antes de colocar el HARD SL"):
        return False
    sl_order = bot.execution.place_hard_sl(
        symbol,
        sl_side_str,
        amount,
        sl_price,
        client_order_id=sl_coid or None,
        params={"positionSide": hedge_position_side} if hedge_position_side else None,
    )
    if not _window("tras colocar el HARD SL"):
        # The trade closed while the order was in flight: never re-save the
        # deleted row nor cancel/close anything else for it. The exchange may
        # still have accepted the stop, so reconcile the exact identity.
        bot.log(
            f"↩️ {symbol}: trade cerrado durante la colocación del HARD SL "
            f"({(sl_order or {}).get('id')}); no se re-escribe el registro."
        )
        _reconcile_orphan_stop_after_close(
            bot, symbol, sl_order, sl_coid, "la colocación del HARD SL"
        )
        return False
    sl_ack_ok, sl_ack_reason = hard_sl_ack_looks_valid(
        sl_order,
        expected_symbol=symbol,
        expected_sl_side=sl_side_for_trade_side(sl_side_str),
        expected_amount=amount,
        expected_stop_price=sl_price,
        price_tick=_price_tick(bot, symbol),
    )
    if sl_order and sl_ack_ok:
        trade["sl_exchange_order_id"] = sl_order.get("id")
        if pending_coid:
            trade["sl_client_order_id"] = pending_coid
            trade["sl_repair_count"] = int(trade.get("sl_repair_count") or 0) + 1
            trade.pop("sl_repair_pending_client_order_id", None)
        trade["hard_sl_attach_fail_count"] = 0
        if not _save_post_place_sl_if_window_open(
            bot,
            str(trade_key or trade.get("trade_key") or symbol),
            symbol,
            trade,
            sl_order.get("id"),
            require_open=guard is not None,
        ):
            # The close landed between the post-place guard and the save: the
            # accepted stop stays in the book unowned (R1-001, same orphan
            # class). Reconcile the exact returned identity.
            _reconcile_orphan_stop_after_close(
                bot, symbol, sl_order, sl_coid, "la colocación del HARD SL"
            )
            return False
        bot.log(f"🛡️ HARD SL recuperado para {symbol}: {sl_order.get('id')}")
        if stale_in_book:
            _cancel_stale_sl(bot, symbol, stale_id, sl_order.get("id"))
        if fallback is not None:
            # The validated ACK covers the full position: verified protection.
            fallback["coverage_verified"] = True
    else:
        # A failed replacement leaves both stale identity fields untouched;
        # pending_coid remains separate for adoption or an idempotent resend.
        if sl_order is not None:
            sl_error = sl_ack_reason or str(
                getattr(bot.execution, "last_hard_sl_error", "") or ""
            )
        else:
            sl_error = str(getattr(bot.execution, "last_hard_sl_error", "") or "")
        if fallback is not None:
            kept = fallback.get("stop")
        else:
            kept = None
        if kept is not None:

            def _record_fallback():
                trade["sl_exchange_order_id"] = kept.get("id")
                kept_client_id = _order_client_id(kept)
                if kept_client_id:
                    trade["sl_client_order_id"] = kept_client_id
                kept_level = adoption_stop_trigger(kept)
                if kept_level is not None:
                    trade["sl"] = kept_level
                if fallback.get("over_budget"):
                    # The kept stop is itself over budget: the saved record
                    # carries the per-trade marker (R4-retained-halt-flag).
                    trade["adoption_risk_budget_exceeded"] = True
                trade["hard_sl_attach_fail_count"] = 0
                trade["status"] = "OPEN"

            bot.log(
                f"⚠️ Reemplazo de HARD SL rechazado en {symbol} ({sl_error[:120]}); "
                f"se conserva el stop verificado {kept.get('id')}."
            )
            if _persist_live_trade(
                bot,
                live_key,
                symbol,
                trade,
                _record_fallback,
                "el SL existente verificado",
                require_open=guard is not None,
            ):
                fallback["retained"] = True
            return False
        if _is_immediate_trigger_rejection(sl_error):
            _emergency_market_close_unprotected(bot, symbol, trade, amount, sl_error)
            return True
        fail_count = int(trade.get("hard_sl_attach_fail_count") or 0) + 1
        trade["hard_sl_attach_fail_count"] = fail_count
        trade["status"] = "HARD_SL_UNPROTECTED"
        with bot.db_lock:
            bot.brain.save_active_trade_state(
                str(trade.get("trade_key") or symbol), trade
            )
        max_retries = int(getattr(Config, "HARD_SL_ATTACH_MAX_RETRIES", 3) or 3)
        if fail_count >= max_retries:
            bot.log(
                f"☢️ HARD_SL_ATTACH_RETRY_EXHAUSTED {symbol}: {fail_count}/{max_retries}. Ejecutando cierre de emergencia."
            )
            _emergency_market_close_unprotected(
                bot,
                symbol,
                trade,
                amount,
                sl_error or "HARD_SL_ATTACH_FAILED_PERSISTENT",
            )
            return True
        _halt_wallet_sync(
            bot,
            "HARD_SL_ATTACH_FAILED_UNPROTECTED",
            {"symbol": symbol, "fail_count": fail_count, "sl_error": sl_error[:180]},
        )
        bot.log(f"⚠️ Riesgo crítico: {symbol} sigue sin HARD SL en exchange")
        return True
    return False


def _parse_iso_dt(value):
    """Parse a timestamp as an aware UTC datetime.

    New rows use ``utc_now_iso()`` (aware); legacy rows were written with naive
    ``datetime.now()``, i.e. local time, which ``astimezone`` interprets as such.
    """
    if not value:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    return parsed.astimezone(UTC)


def _find_open_entry_order(bot, symbol: str, trade: dict):
    fetch_open_orders = getattr(bot.execution, "fetch_open_orders", None)
    if not callable(fetch_open_orders):
        return None
    try:
        open_orders = fetch_open_orders(symbol) or []
    except Exception as error:
        bot.log(f"⚠️ No se pudo inspeccionar orden entry abierta de {symbol}: {error}")
        append_execution_event(
            bot,
            "PARTIAL_FILL_ENTRY_LOOKUP_FAILED",
            {"symbol": symbol, "error": str(error)[:180]},
        )
        return _OPEN_ENTRY_ORDER_LOOKUP_FAILED
    orders_iter = open_orders if isinstance(open_orders, (list, tuple)) else []
    entry_order_id = str(trade.get("entry_exchange_order_id") or "")
    entry_coid = str(trade.get("entry_client_order_id") or "")
    for order in orders_iter:
        if not isinstance(order, dict):
            continue
        order_id = str(order.get("id") or "")
        coid = str(
            order.get("clientOrderId")
            or (order.get("info") or {}).get("clientOrderId")
            or ""
        )
        if entry_order_id and order_id == entry_order_id:
            return order
        if entry_coid and coid == entry_coid:
            return order
    return None


def _manage_partial_fill_trade(bot, symbol: str, trade: dict, info: dict):
    if (
        not trade.get("partial_fill_pending")
        and trade.get("status") != "PARTIAL_FILL_PENDING"
    ):
        return

    executed_amount = float(info.get("amount") or trade.get("amount") or 0.0)
    if executed_amount <= 0:
        return
    requested_amount = float(trade.get("requested_amount") or executed_amount)
    if requested_amount < executed_amount:
        requested_amount = executed_amount

    trade["amount"] = executed_amount
    trade["requested_amount"] = requested_amount
    trade["entry"] = float(info.get("entry") or trade.get("entry") or 0.0)
    remaining_estimated = max(0.0, requested_amount - executed_amount)

    open_entry_order = _find_open_entry_order(bot, symbol, trade)
    if open_entry_order is _OPEN_ENTRY_ORDER_LOOKUP_FAILED:
        trade["remaining_amount"] = remaining_estimated
        trade["status"] = "PARTIAL_FILL_PENDING"
        trade["partial_fill_pending"] = True
        with bot.db_lock:
            bot.brain.save_active_trade_state(
                str(trade.get("trade_key") or symbol), trade
            )
        return

    if open_entry_order is None:
        trade["remaining_amount"] = 0.0
        trade["partial_fill_pending"] = False
        trade["status"] = "OPEN"
        with bot.db_lock:
            bot.brain.save_active_trade_state(
                str(trade.get("trade_key") or symbol), trade
            )
        append_execution_event(
            bot,
            "PARTIAL_FILL_COMPLETED",
            {
                "symbol": symbol,
                "requested_amount": requested_amount,
                "executed_amount": executed_amount,
                "remaining_amount": remaining_estimated,
            },
        )
        return

    started_at = _parse_iso_dt(trade.get("partial_fill_started_at")) or _parse_iso_dt(
        trade.get("open_time")
    )
    now = utc_now()
    if started_at is None:
        started_at = now
    age_seconds = max(0.0, (now - started_at).total_seconds())

    trade["remaining_amount"] = remaining_estimated
    trade["status"] = "PARTIAL_FILL_PENDING"
    trade["partial_fill_pending"] = True

    timeout_s = int(getattr(Config, "PARTIAL_FILL_TIMEOUT_SECONDS", 300) or 300)
    if age_seconds < timeout_s:
        with bot.db_lock:
            bot.brain.save_active_trade_state(
                str(trade.get("trade_key") or symbol), trade
            )
        return

    cancel_order = getattr(bot.execution, "cancel_order", None)
    order_id = str(
        open_entry_order.get("id") or trade.get("entry_exchange_order_id") or ""
    )
    if callable(cancel_order) and order_id:
        try:
            cancel_order(symbol, order_id)
            trade["remaining_amount"] = 0.0
            trade["unfilled_canceled_amount"] = remaining_estimated
            trade["status"] = "OPEN"
            trade["partial_fill_pending"] = False
            with bot.db_lock:
                bot.brain.save_active_trade_state(
                    str(trade.get("trade_key") or symbol), trade
                )
            append_execution_event(
                bot,
                "PARTIAL_FILL_TIMEOUT_CANCEL",
                {
                    "symbol": symbol,
                    "entry_order_id": order_id,
                    "executed_amount": executed_amount,
                    "canceled_amount": remaining_estimated,
                    "age_seconds": round(age_seconds, 3),
                },
            )
            bot.log(
                f"⏱️ PARTIAL_FILL timeout {symbol}: cancelado remanente {remaining_estimated:.6f}"
            )
        except Exception as error:
            trade["status"] = "PARTIAL_FILL_CANCEL_FAILED"
            trade["partial_fill_pending"] = True
            trade["remaining_amount"] = remaining_estimated
            with bot.lock:
                bot.is_paused = True
                bot.integrity_lock_active = True
                setattr(bot, "halt_system_active", True)
                with bot.db_lock:
                    bot.brain.save_active_trade_state(
                        str(trade.get("trade_key") or symbol), trade
                    )
            append_execution_event(
                bot,
                "PARTIAL_FILL_CANCEL_FAILED",
                {
                    "symbol": symbol,
                    "entry_order_id": order_id,
                    "age_seconds": round(age_seconds, 3),
                    "error": str(error)[:180],
                },
            )
            bot.log(f"⚠️ No se pudo cancelar remanente parcial en {symbol}: {error}")
            send_telegram_msg(
                f"🛑 *PARTIAL_FILL_CANCEL_FAILED* {symbol}\n"
                f"No se pudo cancelar remanente {remaining_estimated:.6f}. "
                "HALT activado para reconciliación manual."
            )


def _classify_adopted_stops(
    bot, symbol: str, trade: dict, info: dict, guard=None, plan=None
):
    """Classify existing stops for an adoption by TRIGGER LEVEL (S2).

    Mirrors bootstrap reconciliation through the shared classifier: an existing
    stop at least as protective as the budget target is retained, and only
    genuinely weaker stops are superseded. The order identity (clientOrderId,
    which every manually placed Binance order carries) is never the criterion.

    Returns ``(retained, superseded)`` or ``_HARD_SL_ORDER_LOOKUP_FAILED`` when
    the book cannot be read: the caller then delegates to the shared repair path,
    which halts instead of guessing.
    """
    fetch_open_orders = getattr(bot.execution, "fetch_open_orders", None)
    if not callable(fetch_open_orders):
        return None, []
    if guard is not None and not guard("antes de leer los stops previos"):
        return _ADOPTION_WINDOW_CLOSED
    try:
        open_orders = fetch_open_orders(symbol) or []
    except Exception as error:
        bot.log(
            f"⚠️ No se pudo inspeccionar stops previos de {symbol} al adoptar: {error}"
        )
        return _HARD_SL_ORDER_LOOKUP_FAILED
    # The read is the window: the close can land while the book is in flight.
    if guard is not None and not guard("durante la lectura de los stops previos"):
        return _ADOPTION_WINDOW_CLOSED
    orders = [
        order
        for order in (open_orders if isinstance(open_orders, (list, tuple)) else [])
        if isinstance(order, dict)
    ]
    return classify_adoption_stops(
        {symbol: orders},
        symbol,
        str(trade.get("side") or ""),
        float(trade.get("sl") or 0.0),
        _price_tick(bot, symbol),
        float(info.get("amount") or trade.get("amount") or 0.0),
        plan=plan,
    )


def _adopt_retained_hard_sl(
    bot,
    trade_key: str,
    symbol: str,
    trade: dict,
    retained: dict,
    guard=None,
    over_budget: bool = True,
) -> bool:
    """Adopt an existing stop that already covers the budget by trigger level.

    Nothing is placed and nothing is cancelled: the stronger external protection
    stays in the book, and its exchange/client identity is recorded so later
    syncs recognise it as this trade's HARD SL.
    """
    if guard is not None and not guard("antes de guardar el SL externo retenido"):
        return False

    def _record_retained():
        trade["sl_exchange_order_id"] = retained.get("id")
        retained_client_id = _order_client_id(retained)
        if retained_client_id:
            trade["sl_client_order_id"] = retained_client_id
        trade["hard_sl_attach_fail_count"] = 0
        trade["status"] = "OPEN"
        retained_level = adoption_stop_trigger(retained)
        if retained_level is not None:
            # Record the real protection, not an unplaceable budget target.
            trade["sl"] = retained_level
        if over_budget:
            # The final judgment is on the retained stop: the saved record
            # carries the per-trade over-budget marker (R4-retained-halt-flag).
            trade["adoption_risk_budget_exceeded"] = True
        else:
            # The retained stop is the real protection and fits the budget.
            trade.pop("adoption_risk_budget_exceeded", None)

    if not _persist_live_trade(
        bot,
        trade_key,
        symbol,
        trade,
        _record_retained,
        "el SL externo retenido",
        require_open=True,
    ):
        return False
    bot.log(
        f"🛡️ SL externo verificado para {symbol}: {retained.get('id')} (se conserva)"
    )
    return True


def _cancel_superseded_stops_after_replacement(
    bot, symbol: str, trade: dict, superseded, owned_stop_id: str, guard=None
) -> None:
    """Cancel every superseded stop only after a validated replacement exists.

    ``owned_stop_id`` is the stop recorded before the repair: the shared
    ``_ensure_hard_sl_attached`` path already cancels it once the replacement ACK
    is accepted, so cancelling it here too would only hit a gone order.
    """
    replacement_id = str(trade.get("sl_exchange_order_id") or "")
    if not replacement_id or str(trade.get("status") or "") != "OPEN":
        return
    if guard is not None and not guard("antes de cancelar los stops superseded"):
        return
    if replacement_id in {str(order.get("id") or "") for order in superseded}:
        # No validated replacement: the weaker stop stays as partial protection.
        return
    cancel_superseded_adoption_stops(
        bot,
        symbol,
        [
            order
            for order in superseded
            if str(order.get("id") or "") != str(owned_stop_id or "")
        ],
        replacement_id,
    )


def _adoption_window_open(
    bot, trade_key: str, trade: dict, *, require_open: bool = True
) -> bool:
    """Whether the captured adoption is still the live OPEN record.

    Section D runs outside ``bot.lock``; a ``close_trade`` in between deletes the
    row. Acting on the captured dict would place an orphan HARD SL and re-save the
    deleted trade as OPEN (next sync: LOCAL_TRADE_MISSING_BUT_PROTECTION_EXISTS).

    ``require_open=False`` keeps only the identity half, for shared writers whose
    trade may legitimately persist from a non-OPEN repair state.
    """
    if bot.active_trades.get(trade_key) is not trade:
        return False
    if not require_open:
        return True
    return str(trade.get("status") or "").upper() == "OPEN"


def _adoption_boundary_open(
    bot, trade_key: str, symbol: str, trade: dict, boundary: str
) -> bool:
    """Re-validate the adoption window at ONE network/write boundary (section D).

    The window is checked again at every boundary, never once at the start: the
    close can complete during any exchange read that precedes a write. Stopping
    here leaves no placed stop, no cancellation and no re-save of the deleted row.
    """
    if _adoption_window_open(bot, trade_key, trade):
        return True
    bot.log(
        f"↩️ Adopción {symbol}: trade cerrado {boundary}; sin protección "
        "ni re-escritura del registro eliminado."
    )
    return False


def _adopt_trade_protection(
    bot, trade_key: str, symbol: str, trade: dict, info: dict, plan
):
    """Attach/retain the adopted trade's HARD SL outside ``bot.lock``.

    Retention is decided by the trigger level (shared classifier, S2), so a
    tighter external stop is never replaced because of its clientOrderId. A
    genuinely weaker stop is recorded as the known SL so the shared repair path
    places and validates the replacement FIRST; every superseded stop is
    cancelled only after that ACK is accepted.
    """

    def _window(boundary: str) -> bool:
        return _adoption_boundary_open(bot, trade_key, symbol, trade, boundary)

    retained = None
    superseded = []
    owned_stop_id = ""
    if plan is not None:
        classification = _classify_adopted_stops(
            bot, symbol, trade, info, guard=_window, plan=plan
        )
        if classification is _ADOPTION_WINDOW_CLOSED:
            return
        if classification is not _HARD_SL_ORDER_LOOKUP_FAILED:
            retained, superseded = classification
            if superseded:
                owned_stop_id = str(superseded[0].get("id") or "")
            if owned_stop_id:
                # Record the known weaker stop as the registered SL so the
                # shared repair path replaces it create-validate-cancel. The
                # mutation lives INSIDE the guarded persist: a trade closed or
                # moved while the book was read is never mutated or placed for
                # (R1-owned-stop-id-mutation-outside-guard).
                def _record_owned_stop():
                    trade["sl_exchange_order_id"] = owned_stop_id

                if not _persist_live_trade(
                    bot,
                    trade_key,
                    symbol,
                    trade,
                    _record_owned_stop,
                    "el stop previo conocido",
                    require_open=True,
                ):
                    # The close landed before the superseded stop could be
                    # recorded, so it stays in the book unowned. Reconcile it by
                    # the exact identity this bot provably sent; an external stop
                    # has no provenance to cancel by, so it keeps protecting the
                    # exchange exposure and is only reported (R4-002).
                    orphan_coid = _provable_orphan_client_id(trade, superseded[0])
                    if orphan_coid:
                        _reconcile_orphan_stop_after_close(
                            bot,
                            symbol,
                            superseded[0],
                            orphan_coid,
                            "el stop previo conocido detectado tras el cierre",
                        )
                    else:
                        bot.log(
                            f"↩️ {symbol}: el stop previo conocido {owned_stop_id} "
                            "no se pudo registrar y no tiene una identidad enviada "
                            "por este bot; queda en el libro como protección parcial "
                            "(sin cancelar)."
                        )
                    return
    adopted_side = str(trade.get("side") or "")
    adopted_entry = float(trade.get("entry") or 0.0)
    adopted_amount = float(trade.get("amount") or 0.0)

    def _judge(stop) -> bool:
        # Over budget is judged on the stop that actually protects (S3): a
        # retained (even profitable) stop on its own trigger, else the plan.
        return adoption_over_budget(
            plan,
            stop,
            side=adopted_side,
            entry=adopted_entry,
            amount=adopted_amount,
        )

    over_budget = _judge(retained)
    fallback: dict = {}
    if retained is not None:
        if not _adopt_retained_hard_sl(
            bot,
            trade_key,
            symbol,
            trade,
            retained,
            guard=_window,
            over_budget=over_budget,
        ):
            return
    else:
        # A rejected replacement must not discard a verified full-coverage stop.
        verified = (
            most_protective_verified_stop(superseded, adopted_side, adopted_amount)
            if plan is not None
            else None
        )
        # Always a dict: it doubles as the mutable protection-outcome context
        # (``coverage_verified``, ``retained``, ``over_budget``) for the report.
        fallback = {"stop": verified}
        if verified is not None:
            fallback["over_budget"] = _judge(verified)
        _ensure_hard_sl_attached(
            bot,
            symbol,
            trade,
            info,
            guard=_window,
            trade_key=trade_key,
            fallback=fallback,
        )
        _cancel_superseded_stops_after_replacement(
            bot, symbol, trade, superseded, owned_stop_id, guard=_window
        )
        if fallback is not None and fallback.get("retained"):
            retained = verified
            over_budget = _judge(retained)
    if not over_budget:
        return
    # Report the over-budget adoption even after a fail-safe close: the event
    # documents the budget context, not only the surviving protection. A trade
    # closed (or replaced) while section D ran has no adoption left to report.
    adopted = bot.active_trades.get(trade_key)
    if adopted is not trade:
        return
    # R3-false-protection-report: verified protection comes only from a
    # successful full-coverage verification (readable trigger covering the
    # whole position, or a placement whose full-size ACK was validated) with a
    # plan to judge it. The mere presence of a stop id is NOT verification: a
    # failed replacement leaves the recorded id pointing at a partial stop
    # while the trade stays HARD_SL_UNPROTECTED.
    protection_verified = plan is not None and (
        fallback.get("coverage_verified")
        or (
            retained is not None
            and most_protective_verified_stop([retained], adopted_side, adopted_amount)
            is retained
        )
    )
    halt_adoption_risk_budget(
        bot,
        symbol,
        adoption_risk_budget_details(
            plan,
            symbol=symbol,
            side=adopted_side,
            entry=adopted_entry,
            amount=adopted_amount,
            protection_verified=protection_verified,
            source="wallet_sync",
            retained_trigger=adoption_stop_trigger(retained),
        ),
        append_event_fn=append_execution_event,
    )


def sync_wallet(bot):
    if bool(getattr(Config, "PAPER_MODE", True)):
        return
    try:
        # Usamos fetch_positions para obtener datos precisos y unificados
        # [FIX] Race Condition: Snapshot de active_trades antes de la llamada de red
        with bot.lock:
            active_trades_snapshot = bot.active_trades.copy()

        positions = bot.execution.fetch_positions()
        real_active_on_binance = {}

        # PROTECCIÓN DE INTEGRIDAD: Si Binance devuelve lista vacía pero tenemos trades REALES activos,
        # podría ser un error de API. Verificamos balance para confirmar que no es un error de conexión.
        if not positions and any(
            not trade.get("is_shadow") for trade in active_trades_snapshot.values()
        ):
            if not Config.PAPER_MODE:
                _halt_wallet_sync(
                    bot,
                    "EMPTY_POSITIONS_WITH_LOCAL_REAL_TRADES",
                    {"local_symbols": list(active_trades_snapshot.keys())},
                )
                return
            if bot.get_current_balance() == 0:
                return  # Si balance es 0 y pos es 0, ok. Si no, sospechoso.

        raw_positions = []
        sides_by_symbol = {}
        for pos in positions:
            amount = float(pos.get("contracts") or 0)
            if abs(amount) > 0:
                # Determinación robusta del lado (Long/Short)
                side = "BUY"
                if pos.get("side") == "short":
                    side = "SELL"
                elif pos.get("side") == "long":
                    side = "BUY"
                else:
                    # Fallback a raw info si ccxt no normalizó el side
                    raw_amt = float(pos["info"].get("positionAmt", 0))
                    side = "BUY" if raw_amt > 0 else "SELL"

                # Normalización robusta para evitar purgas erróneas
                symbol = normalize_position_symbol(pos.get("symbol", ""))

                side = normalize_trade_side(side)
                raw_positions.append(
                    {
                        "symbol": symbol,
                        "side": side,
                        "amount": abs(amount),
                        "entry": float(pos.get("entryPrice") or 0),
                        "pnl": float(pos.get("unrealizedPnl") or 0),
                        # Already in the payload: no extra network call here.
                        "mark": reference_price_from_position(pos),
                        # Last price the exchange STOP_MARKET triggers on.
                        "trigger_reference": _trigger_reference_price(bot, symbol, pos),
                    }
                )
                sides_by_symbol.setdefault(symbol, set()).add(side)

        for info in raw_positions:
            symbol = info["symbol"]
            side = info["side"]
            side_key = make_trade_key(symbol, side, force_side=True)
            local_key = find_trade_key(bot.active_trades, symbol, side)
            force_side_key = (
                len(sides_by_symbol.get(symbol, set())) > 1
                or side_key in bot.active_trades
            )
            trade_key = local_key or make_trade_key(
                symbol, side, force_side=force_side_key
            )
            real_active_on_binance[trade_key] = {
                "symbol": symbol,
                "trade_key": trade_key,
                "amount": info["amount"],
                "side": side,
                "entry": info["entry"],
                "pnl": info["pnl"],
                "mark": info["mark"],
                "trigger_reference": info.get("trigger_reference"),
            }

        # LOG DE DIAGNÓSTICO: Ver qué detecta Binance
        if real_active_on_binance:
            bot.log(
                f"🔍 Wallet Sync: Binance reporta {list(real_active_on_binance.keys())}"
            )

        current_balance = bot.get_current_balance()
        balance_lock = getattr(bot, "balance_lock", None)
        if balance_lock:
            with balance_lock:
                bot.balance = current_balance
        else:
            bot.balance = current_balance

        emergency_closed_symbols = set()
        adoptions_to_process = []

        # A. ACTUALIZACIÓN DE PRECIOS REALES (Corrige el PnL) + HARD SL repair.
        # Network-heavy work (_ensure_hard_sl_attached, _manage_partial_fill_trade)
        # runs OUTSIDE bot.lock so the guardian keeps serving other symbols.
        trades_to_process = []
        with bot.lock:
            for trade_key, info in real_active_on_binance.items():
                symbol = info["symbol"]
                if trade_key in bot.active_trades and not bot.active_trades[
                    trade_key
                ].get("is_shadow"):
                    local = bot.active_trades[trade_key]
                    entry_changed = (
                        info["entry"] > 0 and local["entry"] != info["entry"]
                    )
                    # The exchange is authoritative for size even when the
                    # average entry did not move (adds/reductions at same price).
                    amount_changed = (
                        info["amount"] > 0 and local.get("amount") != info["amount"]
                    )
                    if entry_changed:
                        bot.log(
                            f"⚖️ Sincronizando precio {symbol}: {local['entry']} -> {info['entry']}"
                        )
                        local["entry"] = info["entry"]
                    if amount_changed:
                        bot.log(
                            f"⚖️ Sincronizando cantidad {symbol}: {local.get('amount')} -> {info['amount']}"
                        )
                        local["amount"] = info["amount"]
                    synced_entry = float(local.get("entry") or 0.0)
                    if (entry_changed or amount_changed) and synced_entry > 0:
                        local["size_usd"] = synced_entry * float(local["amount"])
                    trades_to_process.append(
                        (trade_key, symbol, bot.active_trades[trade_key], info)
                    )

        for trade_key, symbol, trade, info in trades_to_process:
            emergency_closed = _ensure_hard_sl_attached(
                bot, symbol, trade, info, trade_key=trade_key
            )
            _manage_partial_fill_trade(bot, symbol, trade, info)
            if emergency_closed:
                emergency_closed_symbols.add(trade_key)

        with bot.lock:
            # B. PURGAR trades huerfanos (No están en Binance pero sí en el bot)
            for trade_key in list(bot.active_trades.keys()):
                trade = bot.active_trades[trade_key]
                symbol = str(trade.get("symbol") or trade_key).split("|")[0]
                if (
                    not trade.get("is_shadow")
                    and trade_key not in real_active_on_binance
                    and not Config.PAPER_MODE
                ):
                    open_time = parse_datetime_utc(trade.get("open_time") or utc_now())
                    if (utc_now() - open_time).total_seconds() < 120:
                        continue

                    ambiguous_statuses = {
                        "PENDING_SEND",
                        "ENTRY_ACK_UNKNOWN",
                        "EXIT_STUCK",
                        "CLOSING_INITIATED",
                        "PARTIAL_FILL_PENDING",
                    }
                    status = trade.get("status", "")
                    if status in ambiguous_statuses:
                        bot.log(
                            f"⏳ Wallet sync: {symbol} tiene estado ambiguo ({status}), no purgando"
                        )
                        continue

                    if not _exchange_position_is_flat(bot, symbol):
                        _halt_wallet_sync(
                            bot,
                            "LOCAL_TRADE_MISSING_FROM_SNAPSHOT_NOT_FLAT",
                            {"symbol": symbol, "trade_key": trade_key},
                        )
                        continue

                    existing_sl = _find_existing_hard_sl_order(bot, symbol, trade)
                    if existing_sl is _HARD_SL_ORDER_LOOKUP_FAILED:
                        _halt_wallet_sync(
                            bot,
                            "ORPHAN_PURGE_OPEN_ORDERS_LOOKUP_FAILED",
                            {"symbol": symbol, "trade_key": trade_key},
                        )
                        continue
                    if existing_sl:
                        _halt_wallet_sync(
                            bot,
                            "LOCAL_TRADE_MISSING_BUT_PROTECTION_EXISTS",
                            {
                                "symbol": symbol,
                                "trade_key": trade_key,
                                "sl_exchange_order_id": existing_sl.get("id"),
                            },
                        )
                        continue

                    bot.log(f"🧹 Purgando manual: {symbol}")
                    del bot.active_trades[trade_key]
                    with bot.db_lock:
                        bot.brain.delete_active_trade_state(trade_key)

            # C. ADOPTAR trades nuevos (Si abres algo manual en Binance).
            # El stop se deriva del presupuesto combinado de riesgo (S2); la
            # proteccion se coloca fuera de bot.lock (post-loop).
            for trade_key, info in real_active_on_binance.items():
                symbol = info["symbol"]
                if trade_key in emergency_closed_symbols:
                    continue
                if trade_key in bot.active_trades:
                    continue
                bot.log(
                    f"📥 CARTERA: Detectado nuevo trade en Binance: {symbol}. Sincronizando..."
                )
                base = symbol.split("/")[0]
                sector = next(
                    (
                        key
                        for key, values in Config.SECTORS.items()
                        if any(item.lower() in base.lower() for item in values)
                    ),
                    "OTHE",
                )
                risk_plan = plan_adoption_stop(
                    entry=info["entry"],
                    amount=info["amount"],
                    side=info["side"],
                    balance=float(getattr(bot, "balance", 0.0) or 0.0),
                    risk_fraction=getattr(Config, "RISK_PER_TRADE_PCT", 0.0),
                    price_tick=_price_tick(bot, symbol),
                    reference_price=info.get("trigger_reference") or info.get("mark"),
                )
                if risk_plan is not None:
                    sl = risk_plan["target_stop"]
                else:
                    # Unbounded inputs keep the legacy fail-safe stop (S3).
                    sl = (
                        info["entry"] * 0.95
                        if info["side"] == "BUY"
                        else info["entry"] * 1.05
                    )

                # Generate stable client order IDs for this adopted position
                entry_coid, sl_coid, _tp_coid = generate_order_ids(
                    symbol, info["side"], utc_now().timestamp(), "wallet-sync"
                )

                adopted_trade = {
                    "trade_key": trade_key,
                    "symbol": symbol,
                    "side": info["side"],
                    "entry": info["entry"],
                    "amount": info["amount"],
                    "size_usd": info["entry"] * info["amount"],
                    "open_time": datetime.now(),
                    "pnl": 0.0,
                    "is_shadow": False,
                    "simulated_real": False,
                    "sector": sector,
                    "sl": sl,
                    "tp": 0.0,
                    "trailing_active": False,
                    "early_be_armed": False,
                    "mae_price": info["entry"],
                    "mfe_price": info["entry"],
                    "market_snapshot": {
                        "prob_final": 99.0,
                        "votos": {"G": 99.0},
                        "is_adopted": True,
                    },
                    "status": "OPEN",
                    "entry_client_order_id": entry_coid,
                    "sl_client_order_id": sl_coid,
                    "sl_exchange_order_id": None,
                }
                if risk_plan is not None and risk_plan["over_budget"]:
                    adopted_trade["adoption_risk_budget_exceeded"] = True
                bot.active_trades[trade_key] = adopted_trade
                with bot.db_lock:
                    bot.brain.save_active_trade_state(trade_key, adopted_trade)
                adoptions_to_process.append(
                    (trade_key, symbol, adopted_trade, info, risk_plan)
                )

        # D. PROTEGER las adopciones fuera de bot.lock (red + colocacion).
        # La ventana se re-valida en CADA frontera de red/escritura: el cierre
        # puede completarse en cualquier lectura previa a una escritura.
        for trade_key, symbol, trade, info, risk_plan in adoptions_to_process:
            if not _adoption_boundary_open(
                bot, trade_key, symbol, trade, "entre C y D"
            ):
                continue
            _adopt_trade_protection(bot, trade_key, symbol, trade, info, risk_plan)
    except Exception as error:
        bot.log(f"⚠️ Error Sync: {error}")
        if not Config.PAPER_MODE:
            _halt_wallet_sync(
                bot,
                "WALLET_SYNC_EXCEPTION",
                {"error": str(error)[:220]},
            )
