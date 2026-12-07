import math
import time
from contextlib import nullcontext
from datetime import datetime

from config import Config
from core.execution_safety import (
    hard_sl_ack_looks_valid,
    price_tick_for_symbol,
    sl_side_for_trade_side,
)
from core.execution_telemetry import append_execution_event
from core.kanban_sync import async_actualizar_pnl, async_mover_tarjeta
from core.runtime_metrics import append_runtime_metric
from core.time_utils import monotonic_now, parse_datetime_utc, utc_now
from core.trade_helpers import (
    _calculate_trade_pnl,
    exit_clock_offset_minutes,
    exit_pnl_policy,
    exit_recovery_gap_threshold_minutes,
)
from core.trade_state import TradeStatus
from core.execution_service import _exit_client_order_id
from tools.strategy import Strategy


def _fetch_prices_with_fallback(bot) -> dict:
    with bot.price_lock:
        price_map = bot.live_prices.copy()

    if not price_map:
        try:
            all_prices_raw = bot.execution.fetch_all_prices()
            price_map = {p["symbol"]: p["price"] for p in all_prices_raw}
        except Exception:
            price_map = {}

    return price_map


def _prioritize_symbols(snapshot: dict) -> list:
    real_syms = [s for s in snapshot.keys() if not snapshot[s].get("is_shadow")]
    shadow_syms = [s for s in snapshot.keys() if snapshot[s].get("is_shadow")]
    return real_syms + shadow_syms


def _parse_observed_timestamp(value):
    """Fecha UTC de una marca de observacion, o None si no es interpretable."""
    if value is None or value == "":
        return None
    try:
        return parse_datetime_utc(value)
    except Exception:
        return None


# T8/R1-gap-overcount-after-hard-crash: el sello de observacion se persiste como
# mucho una vez cada este intervalo. Un crash duro solo puede sobre-contar ese
# tramo (15 min) en vez de toda la ventana no persistida, y el coste es como mucho
# una escritura cada 15 min por trade abierto en lugar de una por tick (720/h).
OBSERVATION_PERSIST_MINUTES = 15.0

# T8/R4-silent-baseline-persist-degradation: aviso de escritura fallida como mucho
# una vez por trade y ventana, para que una DB caida no escriba una linea por tick.
OBSERVATION_PERSIST_WARN_MINUTES = 15.0

# trade_key -> instante monotono del ultimo aviso de persistencia fallida.
_OBSERVATION_PERSIST_FAILED_AT: dict[str, float] = {}

# trade_key -> instante (reloj del tick, `now_dt`) del ultimo intento fallido de
# persistir. Calendario en memoria, separado de `last_guardian_check_persisted_at`
# (que solo marca escrituras confirmadas): con el writer lento o caido, reintentar
# en cada tick retendria `db_lock` y retrasaria los chequeos de proteccion. Reutiliza
# la cadencia `OBSERVATION_PERSIST_MINUTES`; no es configuracion publica.
_OBSERVATION_PERSIST_RETRY_AT: dict[str, datetime] = {}

# Estados en los que el guardian no opera el trade: se observa (estampa) pero no
# se persiste, para no resucitar una fila que el cierre esta borrando.
_CLOSING_TRADE_STATES = frozenset(
    {
        TradeStatus.CLOSING_INITIATED.value,
        TradeStatus.EMERGENCY_CLOSE_PENDING.value,
        TradeStatus.EXIT_SENT.value,
        "TP1_EXIT_AMBIGUOUS",
        "HARD_SL_AMEND_FAILED",
        "HARD_SL_AMEND_CANCEL_AMBIGUOUS",
    }
)


def _trade_is_closing(trade: dict) -> bool:
    if bool(trade.get("closing_in_progress")):
        return True
    return str(trade.get("status") or "") in _CLOSING_TRADE_STATES


def _observation_persist_due(trade: dict, now_dt, trade_key: str) -> bool:
    """True cuando toca persistir el sello de observacion (throttle, nunca por tick)."""
    failed_at = _OBSERVATION_PERSIST_RETRY_AT.get(trade_key)
    if failed_at is not None:
        failed_for = (now_dt - failed_at).total_seconds() / 60.0
        if 0.0 <= failed_for < OBSERVATION_PERSIST_MINUTES:
            return False
    last_persisted = _parse_observed_timestamp(
        trade.get("last_guardian_check_persisted_at")
    )
    if last_persisted is None:
        return True
    elapsed_minutes = (now_dt - last_persisted).total_seconds() / 60.0
    if elapsed_minutes < 0.0:
        return True
    return elapsed_minutes >= OBSERVATION_PERSIST_MINUTES


def _warn_observation_persist_failure(bot, trade_key: str, error) -> None:
    """Aviso visible y acotado de una escritura de estado fallida (T8).

    El fallo no puede ser silencioso: sin aviso, el baseline persistido se queda
    viejo mientras el proceso sigue vivo y el hueco real solo aparece en el cierre.
    """
    last_warn = _OBSERVATION_PERSIST_FAILED_AT.get(trade_key)
    now_mono = monotonic_now()
    if last_warn is not None:
        warn_window_s = OBSERVATION_PERSIST_WARN_MINUTES * 60.0
        if (now_mono - last_warn) < warn_window_s:
            return
    _OBSERVATION_PERSIST_FAILED_AT[trade_key] = now_mono
    append_runtime_metric(
        "guardian_observation_persist_failed",
        {"trade_key": trade_key, "error": str(error)},
    )
    log = getattr(bot, "log", None)
    if callable(log):
        log(
            f"⚠️ OBSERVATION_PERSIST_FAILED {trade_key}: {error} | "
            "baseline de observacion no persistido"
        )


def _persist_observation(bot, trade_key: str, trade: dict, now_dt) -> bool:
    """Persiste el estado y solo entonces sella el marcador de throttle (T8).

    `last_guardian_check_persisted_at` es el throttle del baseline persistido: si
    se estampa antes de escribir (o aunque la escritura falle), con la DB caida el
    baseline se congela mientras el marcador avanza, y un crash duro vuelve a
    contar todo el tramo no persistido como tiempo no observado. Por eso el sello
    va despues de una escritura confirmada, y el fallo se avisa con metrica.

    Un trade en cierre no se persiste (resucitaria una fila que el cierre esta
    borrando) y un bot sin escritura de estado o sin `db_lock` no puede tumbar el
    reloj de observacion. Devuelve True solo cuando la escritura se confirmo.
    """
    if _trade_is_closing(trade):
        return False
    save_state = getattr(getattr(bot, "brain", None), "save_active_trade_state", None)
    if not callable(save_state):
        return False
    try:
        with getattr(bot, "db_lock", None) or nullcontext():
            result = save_state(trade_key, trade)
    except Exception as error:  # degradar, nunca tumbar el reloj de observacion
        _OBSERVATION_PERSIST_RETRY_AT[trade_key] = now_dt
        _warn_observation_persist_failure(bot, trade_key, error)
        return False
    if result is False:
        _OBSERVATION_PERSIST_RETRY_AT[trade_key] = now_dt
        _warn_observation_persist_failure(
            bot, trade_key, "save_active_trade_state devolvio False"
        )
        return False
    trade["last_guardian_check_persisted_at"] = now_dt.isoformat()
    _OBSERVATION_PERSIST_FAILED_AT.pop(trade_key, None)
    _OBSERVATION_PERSIST_RETRY_AT.pop(trade_key, None)
    return True


def _observe_trade_clock(bot, symbol: str, trade: dict, now_dt=None) -> bool:
    """Marca el trade como observado y acumula el hueco de monitoreo (S1/S6/S7).

    Usa `last_guardian_check` como ultima observacion conocida (o `open_time` si
    nunca hubo una) y suma al unico escalar `clock_offset_minutes` los minutos en
    que el bot no estaba mirando el trade. Devuelve True cuando detecta un hueco
    y persiste el estado para que el cierre pueda etiquetarlo (S2).

    T8: el sello tambien se persiste periodicamente con throttle, para que un
    crash duro no convierta toda la ventana no persistida en tiempo no observado.
    """
    now_dt = now_dt or utc_now()
    trade_key = str(trade.get("trade_key") or symbol)
    baseline = _parse_observed_timestamp(trade.get("last_guardian_check"))
    if baseline is None:
        baseline = _parse_observed_timestamp(trade.get("open_time"))

    # S6/T7: el umbral se sanea en el punto de comparacion para que un valor no
    # positivo o no numerico no convierta cada tick normal en un hueco. Se calcula
    # siempre (no solo cuando hay baseline) para que el log del hueco no pueda
    # publicar un valor de arranque que el codigo nunca aplico (T8/R2-001+R3-001).
    gap_threshold = exit_recovery_gap_threshold_minutes(
        Config.EXIT_RECOVERY_GAP_MINUTES
    )
    gap_minutes = 0.0
    if baseline is not None:
        elapsed_minutes = (now_dt - baseline).total_seconds() / 60.0
        if elapsed_minutes > gap_threshold:
            gap_minutes = elapsed_minutes

    trade["last_guardian_check"] = now_dt.isoformat()

    if gap_minutes > 0.0:
        trade["clock_offset_minutes"] = exit_clock_offset_minutes(trade) + gap_minutes
        trade["recovery_gap_minutes"] = gap_minutes
        trade["recovery_gap_at"] = now_dt.isoformat()
        trade["recovery_gap_count"] = int(trade.get("recovery_gap_count") or 0) + 1
        bot.log(
            f"⏱️ RECOVERY_GAP {symbol}: {gap_minutes:.1f}m sin observacion | "
            f"offset_acumulado={trade['clock_offset_minutes']:.1f}m | "
            f"umbral={gap_threshold:.1f}m"
        )
        # T8/R4-closing-gap-marker-stamp-without-save: el sello del throttle va
        # con la escritura; en un trade en cierre no hay escritura ni sello.
        _persist_observation(bot, trade_key, trade, now_dt)
        return True

    if baseline is not None and _observation_persist_due(trade, now_dt, trade_key):
        _persist_observation(bot, trade_key, trade, now_dt)
    return False


def _sl_tightened(side: str, previous_sl: float, new_sl: float) -> bool:
    if previous_sl <= 0.0 or new_sl <= 0.0:
        return False
    if str(side).upper() == "BUY":
        return new_sl > previous_sl
    return new_sl < previous_sl


def _sync_tightened_hard_sl(bot, symbol: str, trade: dict, previous_sl: float) -> None:
    trade_key = str(trade.get("trade_key") or symbol)
    symbol = str(trade.get("symbol") or symbol).split("|")[0]
    if Config.PAPER_MODE or trade.get("is_shadow", False):
        return
    new_sl = float(trade.get("sl") or 0.0)
    if not _sl_tightened(str(trade.get("side") or "BUY"), previous_sl, new_sl):
        return

    old_order_id = str(trade.get("sl_exchange_order_id") or "")
    if not old_order_id:
        return

    amend_count = int(trade.get("sl_amend_count") or 0) + 1
    base_coid = str(trade.get("sl_client_order_id") or "SL")
    new_coid = f"{base_coid[:28]}A{amend_count:03d}"
    amount = float(trade.get("amount") or 0.0)
    if amount <= 0.0:
        return

    trade_side = str(trade.get("side") or "BUY")
    hedge_position_side = (
        ("LONG" if trade_side.upper() == "BUY" else "SHORT")
        if bool(getattr(bot, "is_hedge_mode", False))
        else None
    )
    new_order = bot.execution.place_hard_sl(
        symbol,
        trade_side,
        amount,
        new_sl,
        client_order_id=new_coid,
        params={"positionSide": hedge_position_side} if hedge_position_side else None,
    )
    sl_ack_ok, sl_ack_reason = hard_sl_ack_looks_valid(
        new_order,
        expected_symbol=symbol,
        expected_sl_side=sl_side_for_trade_side(trade_side),
        expected_amount=amount,
        expected_stop_price=new_sl,
        price_tick=price_tick_for_symbol(
            getattr(bot.execution, "exchange", None), symbol
        ),
    )
    if not new_order or not sl_ack_ok:
        ack_detail = sl_ack_reason or str(
            getattr(bot.execution, "last_hard_sl_error", "") or ""
        )
        bot.is_paused = True
        bot.integrity_lock_active = True
        setattr(bot, "halt_system_active", True)
        trade["status"] = "HARD_SL_AMEND_FAILED"
        with bot.db_lock:
            bot.brain.save_active_trade_state(trade_key, trade)
        append_execution_event(
            bot,
            "HARD_SL_AMEND_FAILED_HALT",
            {
                "symbol": symbol,
                "old_sl": previous_sl,
                "new_sl": new_sl,
                "ack_reason": ack_detail[:160],
            },
        )
        append_runtime_metric(
            "halt",
            {
                "reason": "HARD_SL_AMEND_FAILED",
                "symbol": symbol,
                "old_sl": previous_sl,
                "new_sl": new_sl,
                "ack_reason": ack_detail[:120],
            },
        )
        bot.log(
            f"🛑 HARD_SL_AMEND_FAILED {symbol}: SL local {previous_sl} -> {new_sl} "
            f"(ack={ack_detail[:120]})"
        )
        return

    cancel_order = getattr(bot.execution, "cancel_order", None)
    if callable(cancel_order):
        try:
            cancel_order(symbol, old_order_id)
        except Exception as error:
            bot.is_paused = True
            bot.integrity_lock_active = True
            setattr(bot, "halt_system_active", True)
            trade["status"] = "HARD_SL_AMEND_CANCEL_AMBIGUOUS"
            trade["sl_exchange_order_id"] = new_order.get("id")
            trade["sl_client_order_id"] = new_coid
            trade["hard_sl_price"] = new_sl
            trade["sl_amend_count"] = amend_count
            with bot.db_lock:
                bot.brain.save_active_trade_state(trade_key, trade)
            append_execution_event(
                bot,
                "HARD_SL_AMEND_CANCEL_AMBIGUOUS_HALT",
                {
                    "symbol": symbol,
                    "old_order_id": old_order_id,
                    "new_order_id": new_order.get("id"),
                    "error": str(error)[:180],
                },
            )
            append_runtime_metric(
                "halt",
                {
                    "reason": "HARD_SL_AMEND_CANCEL_AMBIGUOUS",
                    "symbol": symbol,
                    "old_order_id": old_order_id,
                    "new_order_id": new_order.get("id"),
                },
            )
            bot.log(
                f"🛑 HARD_SL_AMEND_CANCEL_AMBIGUOUS {symbol}/{old_order_id}: {error}"
            )
            return

    trade["sl_exchange_order_id"] = new_order.get("id")
    trade["sl_client_order_id"] = new_coid
    trade["hard_sl_price"] = new_sl
    trade["sl_amend_count"] = amend_count
    with bot.db_lock:
        bot.brain.save_active_trade_state(trade_key, trade)
    append_execution_event(
        bot,
        "HARD_SL_AMENDED",
        {
            "symbol": symbol,
            "old_sl": previous_sl,
            "new_sl": new_sl,
            "old_order_id": old_order_id,
        },
    )
    append_runtime_metric(
        "hard_sl",
        {"event": "amended", "symbol": symbol, "old_sl": previous_sl, "new_sl": new_sl},
    )


def _tp1_confirmed_fill(
    order: dict | None, current_amount: float, requested_amount: float
) -> float | None:
    if not isinstance(order, dict):
        return None
    exit_state = str(order.get("exit_state") or "").upper()
    status = str(order.get("status") or "").lower()
    if exit_state != "FILLED" and status not in {"closed", "filled"}:
        return None
    filled = order.get("filled")
    if filled is None or isinstance(filled, bool):
        return None
    try:
        parsed_fill = float(filled)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed_fill) or parsed_fill <= 0.0:
        return None
    tolerance = max(1e-12, abs(requested_amount) * 1e-9)
    if (
        parsed_fill > requested_amount + tolerance
        or parsed_fill > current_amount + tolerance
    ):
        return None
    return min(parsed_fill, current_amount)


def _mark_tp1_local(
    bot, symbol: str, trade: dict, filled_amount: float | None = None
) -> None:
    trade_key = str(trade.get("trade_key") or symbol)
    current_amount = float(trade.get("amount") or 0.0)
    if filled_amount is None:
        remaining_ratio = 1 - Config.TP1_PERCENT / 100
        remaining_amount = current_amount * remaining_ratio
    else:
        remaining_amount = max(0.0, current_amount - filled_amount)
        remaining_ratio = (
            remaining_amount / current_amount if current_amount > 0.0 else 0.0
        )
    trade["tp1_triggered"] = True
    trade["size_usd"] = float(trade.get("size_usd") or 0.0) * remaining_ratio
    trade["amount"] = remaining_amount
    with bot.db_lock:
        bot.brain.save_active_trade_state(trade_key, trade)


def _halt_tp1_ambiguous(bot, symbol: str, trade: dict, error: str) -> None:
    trade_key = str(trade.get("trade_key") or symbol)
    bot.is_paused = True
    bot.integrity_lock_active = True
    setattr(bot, "halt_system_active", True)
    trade["status"] = "TP1_EXIT_AMBIGUOUS"
    with bot.db_lock:
        bot.brain.save_active_trade_state(trade_key, trade)
    append_execution_event(
        bot, "TP1_EXIT_AMBIGUOUS_HALT", {"symbol": symbol, "error": error[:180]}
    )
    append_runtime_metric(
        "halt", {"reason": "TP1_EXIT_AMBIGUOUS", "symbol": symbol, "error": error[:180]}
    )
    bot.log(f"🛑 TP1_EXIT_AMBIGUOUS {symbol}: {error}")


def _handle_tp1(bot, symbol: str, trade: dict, current_price: float) -> bool:
    """Handle TP1 partial close. Returns True when TP1 logic ran."""
    if not Config.TP1_ENABLED or trade.get("tp1_triggered", False):
        return False
    # Never retry an ambiguous TP1: it is HALTed and must be reconciled first.
    if trade.get("status") == "TP1_EXIT_AMBIGUOUS":
        return False
    if float(trade.get("pnl") or 0.0) < Config.TP1_LEVEL:
        return False

    try:
        current_amount = float(trade.get("amount") or 0.0)
    except (TypeError, ValueError):
        current_amount = 0.0
    if not math.isfinite(current_amount) or current_amount <= 0.0:
        _halt_tp1_ambiguous(bot, symbol, trade, "invalid local position amount")
        return True
    close_amount = current_amount * (Config.TP1_PERCENT / 100)
    if not math.isfinite(close_amount) or close_amount <= 0.0:
        _halt_tp1_ambiguous(bot, symbol, trade, "invalid TP1 close amount")
        return True

    bot.log(f"🎯 TP1 HIT: {symbol} - Cerrando 50% @ +{Config.TP1_LEVEL}%")

    if Config.PAPER_MODE or trade.get("is_shadow", False):
        _mark_tp1_local(bot, symbol, trade)
        return True

    # Stable client order id for this trade's TP1, so an ambiguous result can be
    # reconciled instead of blindly re-sending a new reduction.
    tp1_client_id = trade.get("tp1_client_order_id")
    if not tp1_client_id:
        tp1_client_id = _exit_client_order_id(
            symbol,
            "SELL" if trade["side"] == "BUY" else "BUY",
            "tp1",
            0,
        )
        trade["tp1_client_order_id"] = tp1_client_id

    try:
        params: dict[str, object] = {"reduceOnly": True}
        if bot.is_hedge_mode:
            params["positionSide"] = "LONG" if trade["side"] == "BUY" else "SHORT"
        order = bot.execution.create_reduce_only_market_order(
            symbol,
            "SELL" if trade["side"] == "BUY" else "BUY",
            close_amount,
            params=params,
            client_order_id=str(tp1_client_id),
        )
    except Exception as error:
        # Reconcile before halting: the order may have been accepted.
        recovered = None
        try:
            recovered = bot.execution.fetch_order_by_client_id(
                symbol, str(tp1_client_id)
            )
        except Exception:
            recovered = None
        filled_amount = (
            _tp1_confirmed_fill(recovered, current_amount, close_amount)
            if recovered
            else None
        )
        if filled_amount is not None:
            _mark_tp1_local(bot, symbol, trade, filled_amount)
            return True
        _halt_tp1_ambiguous(bot, symbol, trade, str(error))
        return True

    filled_amount = _tp1_confirmed_fill(order, current_amount, close_amount)
    if filled_amount is None:
        # Reconcile by client id before treating as ambiguous.
        recovered = None
        try:
            recovered = bot.execution.fetch_order_by_client_id(
                symbol, str(tp1_client_id)
            )
        except Exception:
            recovered = None
        filled_amount = (
            _tp1_confirmed_fill(recovered, current_amount, close_amount)
            if recovered
            else None
        )
        if filled_amount is not None:
            _mark_tp1_local(bot, symbol, trade, filled_amount)
            return True
        _halt_tp1_ambiguous(
            bot,
            symbol,
            trade,
            f"reduce-only TP1 not confirmed filled; status={(order or {}).get('status', 'N/A')}",
        )
        return True

    _mark_tp1_local(bot, symbol, trade, filled_amount)
    return True


def run_guardian_loop(bot):
    bot.log("🛡️ Guardián OK.")
    last_heavy = 0.0
    last_wallet_sync = 0.0
    while bot.is_running:
        loop_started = time.perf_counter()
        try:
            with bot.lock:
                snapshot = bot.active_trades.copy()

            # --- [SRE] VENTANA SEGURA DE RECARGA (Hot-Swap) ---
            # Si hay un modelo pendiente y NO tenemos trades abiertos, recargamos ahora.
            if bot.brain.pending_model_update and not snapshot:
                bot.log(
                    "🛡️ Guardián detecta ventana segura (0 trades). Iniciando Hot-Swap de modelo..."
                )
                bot.brain.reload_ghost_model(bot)

            # [v118] BAILOUT PRIORITARIO: Monitoreo de integridad de señales (Smart Exit)
            bot.monitor_open_trades()

            syms = list(snapshot.keys())
            if not syms:
                time.sleep(1)
                continue

            price_map = _fetch_prices_with_fallback(bot)
            sorted_syms = _prioritize_symbols(snapshot)

            for s in sorted_syms:
                try:
                    t = snapshot.get(s)
                    if not t:
                        continue

                    # S1/S6/T8: reloj de observacion. Se sella para todo trade que el
                    # loop toca, antes de las guardas que lo omiten: un trade saltado
                    # (p.ej. PARTIAL_FILL) sigue vigilado, asi que el tramo omitido no
                    # puede contabilizarse como hueco de monitoreo. Un hueco de
                    # apagado real si se acumula; un tick normal no acumula nada.
                    _observe_trade_clock(bot, s, t)

                    if (
                        t.get("closing_in_progress")
                        or t.get("status") == TradeStatus.CLOSING_INITIATED.value
                        or t.get("status") == "TP1_EXIT_AMBIGUOUS"
                    ):
                        continue
                    if t.get("status") in {
                        TradeStatus.PARTIAL_FILL.value,
                        TradeStatus.PARTIAL_FILL_PENDING.value,
                    }:
                        current_conf = t.get("current_confidence", 50.0)
                        entry_conf = t.get("entry_confidence", 75.0)
                        is_shadow = t.get("is_shadow", False)
                        threshold = (
                            Config.SMART_EXIT_THRESHOLD_SHADOW
                            if is_shadow
                            else Config.SMART_EXIT_THRESHOLD_REAL
                        )
                        abort_needed, abort_reason = bot.risk_engine.should_abort_trade(
                            entry_conf, current_conf, threshold
                        )
                        if abort_needed:
                            append_execution_event(
                                bot,
                                "GUARDIAN_PARTIAL_ABORTED",
                                {
                                    "symbol": s,
                                    "status": t.get("status"),
                                    "entry_conf": float(entry_conf),
                                    "current_conf": float(current_conf),
                                    "reason": abort_reason,
                                },
                            )
                            bot.abort_partial_trade(
                                s,
                                f"PARTIAL_ABORT: {abort_reason}",
                                t.get("last_price", 0.0),
                            )
                            continue
                        append_execution_event(
                            bot,
                            "GUARDIAN_PARTIAL_OBSERVED",
                            {
                                "symbol": s,
                                "status": t.get("status"),
                                "amount": float(t.get("amount") or 0.0),
                                "remaining_amount": float(
                                    t.get("remaining_amount") or 0.0
                                ),
                            },
                        )
                        bot.log(
                            f"🧭 GUARDIAN PARTIAL {s}: observado {t.get('status')} y omitido para evitar desincronía"
                        )
                        continue

                    # S1/S6: reloj de observacion (ya sellado arriba, antes de las
                    # guardas de omision).

                    # Armamos el bailout de confianza solo cuando ya existe una lectura válida.
                    # Antes de eso usamos la confianza de entrada como baseline para no abortar con un fallback ficticio.
                    ot = t.get("open_time")
                    if isinstance(ot, str):
                        ot = parse_datetime_utc(ot)
                    elif ot is not None:
                        ot = parse_datetime_utc(ot)
                    else:
                        ot = utc_now()

                    current_conf = t.get(
                        "current_confidence", t.get("entry_confidence", 75.0)
                    )
                    entry_conf = t.get("entry_confidence", 75.0)
                    bailout_armed = (utc_now() - ot).total_seconds() >= (15 * 60)
                    abort_needed = False
                    abort_reason = "CONF_BAILOUT_COOLDOWN"
                    trade_is_ttf = str(
                        t.get("strategy_engine", "")
                    ).lower() == "triple_tf" or bool(t.get("ttf_metrics"))
                    if bailout_armed and not trade_is_ttf:
                        abort_needed, abort_reason = bot.risk_engine.should_abort_trade(
                            entry_conf,
                            current_conf,
                            (
                                Config.SMART_EXIT_THRESHOLD_SHADOW
                                if t.get("is_shadow", False)
                                else Config.SMART_EXIT_THRESHOLD_REAL
                            ),
                        )

                    if abort_needed:
                        binance_symbol = s.replace("/", "")
                        abort_price = float(t.get("last_price") or 0.0)
                        if abort_price <= 0 and binance_symbol in price_map:
                            abort_price = float(price_map[binance_symbol])
                        if abort_price <= 0:
                            try:
                                abort_price = float(
                                    bot.execution.fetch_ticker(s)["last"]
                                )
                            except Exception:
                                abort_price = float(t.get("entry") or 0.0)
                        elapsed_mins = max(0.0, (utc_now() - ot).total_seconds() / 60.0)
                        defer_exit, defer_reason = (
                            bot.risk_engine.should_defer_confidence_exit_for_fee_noise(
                                t,
                                abort_price,
                                elapsed_mins,
                                abort_reason,
                            )
                        )
                        entry_price = float(t.get("entry") or 0.0)
                        amount = float(t.get("amount") or 0.0)
                        if entry_price > 0 and amount > 0:
                            gross_usd = (abort_price - entry_price) * amount
                            if str(t.get("side") or "BUY").upper() == "SELL":
                                gross_usd *= -1
                            notional = entry_price * amount
                            gross_pct = (
                                (gross_usd / notional) * 100.0 if notional > 0 else 0.0
                            )
                            fee_floor_usd = (
                                entry_price * amount * Config.VIRTUAL_FEE
                            ) + (abort_price * amount * Config.VIRTUAL_FEE)
                            fee_floor_pct = (
                                (fee_floor_usd / notional) * 100.0
                                if notional > 0
                                else 0.0
                            )
                            votes = dict(
                                (t.get("last_confidence_trace") or {}).get("votes")
                                or {}
                            )
                            side_key = str(t.get("side") or "BUY").upper()
                            dominant_killer = (
                                max(
                                    votes.items(),
                                    key=lambda item: float(item[1] or 0.0),
                                )[0]
                                if votes and side_key == "SELL"
                                else (
                                    min(
                                        votes.items(),
                                        key=lambda item: float(item[1] or 0.0),
                                    )[0]
                                    if votes
                                    else "UNKNOWN"
                                )
                            )
                            db_lock = getattr(bot, "db_lock", None)
                            with db_lock or nullcontext():
                                audit_id = bot.brain.upsert_confidence_exit_audit(
                                    {
                                        "entry_client_order_id": t.get(
                                            "entry_client_order_id"
                                        ),
                                        "symbol": s,
                                        "side": side_key,
                                        "is_shadow": bool(t.get("is_shadow", False)),
                                        "entry_price": entry_price,
                                        "amount": amount,
                                        "entry_time": t.get("open_time"),
                                        "entry_confidence": float(
                                            t.get("entry_confidence") or 0.0
                                        ),
                                        "floor_confidence": float(current_conf or 0.0),
                                        "confidence_drop_pct": (
                                            (
                                                (
                                                    float(
                                                        t.get("entry_confidence") or 0.0
                                                    )
                                                    - float(current_conf or 0.0)
                                                )
                                                / float(
                                                    t.get("entry_confidence") or 1.0
                                                )
                                                * 100.0
                                            )
                                            if float(t.get("entry_confidence") or 0.0)
                                            > 0
                                            else 0.0
                                        ),
                                        "floor_price": abort_price,
                                        "gross_pnl_at_conf_drop_usd": gross_usd,
                                        "gross_pnl_at_conf_drop_pct": gross_pct,
                                        "fee_floor_usd": fee_floor_usd,
                                        "fee_floor_pct": fee_floor_pct,
                                        "fee_noise_zone": defer_exit,
                                        "guard_reason": defer_reason
                                        if defer_exit
                                        else "NO_DEFER",
                                        "trigger_reason": abort_reason,
                                        "votes": votes,
                                        "dominant_killer": dominant_killer,
                                        "defer_increment": 1 if defer_exit else 0,
                                    }
                                )
                            if audit_id:
                                t["confidence_exit_audit_id"] = audit_id
                        if defer_exit:
                            bot.log(
                                f"🪙 FEE_NOISE_GUARD {s}: bailout diferido | {defer_reason}"
                            )
                            continue
                        bot.log(
                            f"🚨 [v118-BAILOUT] {s}: Abortando por degradación de señal."
                        )
                        bot._guardian_stats["bailout_count"] += 1
                        bot.close_trade(
                            s,
                            abort_reason,
                            abort_price,
                            latency_context={
                                "trigger": "BAILOUT_GUARDIAN",
                                "signal_ts": time.perf_counter(),
                                "entry_conf": entry_conf,
                                "exit_conf": current_conf,
                            },
                        )
                        continue

                    # Lógica de obtención de precio optimizada
                    binance_symbol = s.replace("/", "")
                    if binance_symbol in price_map:
                        curr = float(price_map[binance_symbol])
                    else:
                        # Fallback a fetch_ticker individual solo si el endpoint masivo falló o el par es nuevo
                        try:
                            curr = float(bot.execution.fetch_ticker(s)["last"])
                        except Exception as fetch_e:
                            bot.log(
                                f"Guardian: No se pudo obtener precio para {s}: {fetch_e}"
                            )
                            continue  # Saltar al siguiente símbolo si no se puede obtener el precio
                    t["last_price"] = curr

                    # MAE/MFE Tracking (Maximum Adverse/Favorable Excursion)
                    side = t.get("side", "BUY")
                    entry_px = float(t.get("entry") or curr)
                    if side == "BUY":
                        if curr < t.get("mae_price", entry_px):
                            t["mae_price"] = curr
                        if curr > t.get("mfe_price", entry_px):
                            t["mfe_price"] = curr
                    else:
                        if curr > t.get("mae_price", entry_px):
                            t["mae_price"] = curr
                        if curr < t.get("mfe_price", entry_px):
                            t["mfe_price"] = curr

                    # PnL Dinámico: base y limite salen de la misma politica.
                    percent_on_margin, max_loss = exit_pnl_policy(t)
                    pnl_core = _calculate_trade_pnl(
                        side=t.get("side", "BUY"),
                        entry_price=float(t.get("entry") or 0.0),
                        exit_price=curr,
                        amount=float(t.get("amount") or 0.0),
                        leverage=t.get("leverage", 1),
                        fee_rate=Config.VIRTUAL_FEE,
                        margin_used=t.get("margin_used"),
                        percent_on_margin=percent_on_margin,
                    )
                    t["pnl"] = pnl_core["net_pct"]

                    if t["pnl"] > t.get("peak_pnl", -999):
                        t["peak_pnl"] = t["pnl"]

                    # --- HARD STOP LOSS: Límite absoluto de pérdida (PRIORIDAD MÁXIMA) ---
                    # Debe ejecutarse ANTES que cualquier otra lógica de salida (exit engine,
                    # time decay, trailing, price SL) para evitar que trades con PnL peor que
                    # el Hard SL se cierren con otra etiqueta (e.g. TIME_DECAY_ESCAPE_VELOCITY).
                    if t["pnl"] <= max_loss:
                        bot.close_trade(s, f"Hard SL ({max_loss}%)", curr)
                        continue

                    # --- INTEGRACIÓN KANBAN ---
                    if t.get("kanban_item_id"):
                        if t.get("status") == "OPEN" and not t.get(
                            "kanban_moved_to_open"
                        ):
                            t["kanban_moved_to_open"] = True
                            async_mover_tarjeta(
                                t["kanban_item_id"], "Posiciones Abiertas"
                            )
                        async_actualizar_pnl(t["kanban_item_id"], t["pnl"], curr)

                    # Exit Engine v118 (dinámico y persistente)
                    if bool(getattr(Config, "EXIT_ENGINE_V1_ENABLED", True)):
                        snap_ctx = t.get("market_snapshot", {}) or {}
                        current_atr = float(
                            t.get("entry_atr")
                            or snap_ctx.get("atr")
                            or snap_ctx.get("atr_pct", 0.0) * t.get("entry", 0.0)
                            or 0.0
                        )

                        previous_sl = float(t.get("sl") or 0.0)
                        exit_eval = bot.exit_engine.evaluate_exit(
                            trade=t,
                            current_price=curr,
                            current_atr=current_atr,
                            threshold_factor=(
                                Config.SMART_EXIT_THRESHOLD_SHADOW
                                if t.get("is_shadow", False)
                                else Config.SMART_EXIT_THRESHOLD_REAL
                            ),
                        )
                        _sync_tightened_hard_sl(bot, s, t, previous_sl)
                        now_ts = monotonic_now()
                        last_log_ts = float(bot._exit_eval_last_log.get(s, 0.0))
                        if now_ts - last_log_ts >= 120:
                            bot._exit_eval_last_log[s] = now_ts
                            bot.log(
                                f"🧭 EXIT_EVAL {s}: reason={exit_eval.get('reason')} pnl={t.get('pnl', 0.0):.2f}%"
                            )
                        if bool(exit_eval.get("should_exit", False)):
                            exit_reason = str(exit_eval.get("reason", "EXIT_ENGINE"))
                            bot.close_trade(s, exit_reason, curr)
                            continue

                    tp_price = float(t.get("tp") or 0.0)
                    if tp_price > 0.0:
                        if (t["side"] == "BUY" and curr >= tp_price) or (
                            t["side"] == "SELL" and curr <= tp_price
                        ):
                            t["tp_triggered"] = True
                            t["tp_trigger_price"] = curr
                            bot.close_trade(s, "TAKE_PROFIT", curr)
                            continue

                    # Fallback legacy de break-even (solo si Exit Engine v1 está desactivado).
                    if (
                        not bool(getattr(Config, "EXIT_ENGINE_V1_ENABLED", True))
                        and t["pnl"] >= Config.EARLY_BREAKEVEN_ACTIVATION_PNL
                        and not t.get("early_be_armed", False)
                    ):
                        be_fee_buffer = max(Config.VIRTUAL_FEE * 2, 0.0)
                        if t["side"] == "BUY":
                            be_sl = t["entry"] * (1.0 + be_fee_buffer)
                            should_tighten = be_sl > t.get("sl", 0)
                        else:
                            be_sl = t["entry"] * (1.0 - be_fee_buffer)
                            current_sl = t.get("sl", float("inf"))
                            should_tighten = be_sl < current_sl

                        if should_tighten:
                            previous_be_sl = float(t.get("sl") or 0.0)
                            t["sl"] = be_sl
                            _sync_tightened_hard_sl(bot, s, t, previous_be_sl)
                        t["early_be_armed"] = True
                        bot.log(
                            f"🛡️ EARLY BE {s}: PnL {t['pnl']:.2f}% >= {Config.EARLY_BREAKEVEN_ACTIVATION_PNL:.2f}% | "
                            f"SL ajustado a break-even con fees ({be_sl:.6f})."
                        )

                    # PARÁMETROS UNIFICADOS: Trailing basado en ATR dinámico
                    # [v119] Trailing activo cuando PnL >= 2.0x ATR (antes 0.8% fijo)
                    trailing_activation_atr = Config.ATR_TP1_MULTIPLIER  # 2.0x ATR
                    regime = getattr(bot, "market_regime", "RANGE") or "RANGE"
                    range_mult = float(
                        getattr(Config, "EXIT_RANGE_ACTIVATION_MULT", 1.5)
                        if regime == "RANGE"
                        else 1.0
                    )
                    if trailing_activation_atr > 0:
                        entry_atr = float(t.get("entry_atr", 0) or 0)
                        entry_price = float(t.get("entry", 0) or 0)
                        if entry_atr > 0 and entry_price > 0:
                            trailing_pnl_pct = (
                                (entry_atr * trailing_activation_atr / entry_price)
                                * 100
                                * range_mult
                            )
                        else:
                            trailing_pnl_pct = (
                                Config.TRAILING_ACTIVATION_PNL * range_mult
                            )
                    else:
                        trailing_pnl_pct = Config.TRAILING_ACTIVATION_PNL * range_mult

                    if t["pnl"] >= trailing_pnl_pct:
                        t["trailing_active"] = True
                        if not t.get("trailing_activated_logged"):
                            bot.log(
                                f"🎯 TRAILING ARMED {s}: PnL {t['pnl']:.2f}% >= {trailing_pnl_pct:.2f}% (2.0x ATR)"
                            )
                            t["trailing_activated_logged"] = True

                    # Time Limit
                    # Time limit controlado por Config
                    # [SMART TIME LIMIT v118] No cerrar si va ganando (PnL > 0)
                    # S1/S3: la duracion se mide en tiempo observado; el apagado no
                    # cuenta. Sin offset es identicamente el reloj de pared.
                    duration_mins = (
                        utc_now() - ot
                    ).total_seconds() / 60 - exit_clock_offset_minutes(t)
                    if duration_mins >= Config.MAX_TRADE_DURATION_MINUTES:
                        if (
                            t["pnl"] <= 0
                            or duration_mins >= Config.MAX_TRADE_DURATION_MINUTES * 2
                        ):
                            bot.close_trade(
                                s,
                                f"Time Limit {Config.MAX_TRADE_DURATION_MINUTES}m{' (Force)' if t['pnl'] > 0 else ''}",
                                curr,
                            )
                            continue
                        else:
                            if not t.get("time_limit_warning"):
                                bot.log(
                                    f"⏳ {s}: Superado Time Limit {Config.MAX_TRADE_DURATION_MINUTES}m pero PnL {t['pnl']:.2f}% > 0. Manteniendo..."
                                )
                                t["time_limit_warning"] = True

                    # --- NUEVO: DYNAMIC TRAILING (GHOST SENSITIVE) ---
                    # Si el trade va ganando (>0.5%) pero el Agente Ghost detecta peligro, apretamos a Break Even.
                    # [FIX] Solo activo para RF. LSTM requiere secuencia de 60 velas no disponible en bucle rápido.
                    if (
                        t["pnl"] > 0.5
                        and not t.get("ghost_checked", False)
                        and bot.ghost_model
                        and bot.ghost_model_type == "RF"
                    ):
                        try:
                            # Reconstruimos features rápidas (aproximación para velocidad)
                            snap = t.get("market_snapshot", {})
                            # Actualizamos precio actual en el snapshot para la IA
                            snap["close"] = curr
                            features = Strategy.prepare_ghost_features(
                                snap.get("rsi", 50),
                                snap.get("adx", 20),
                                snap.get("vol_rel", 0),
                            )

                            if hasattr(bot.ghost_model, "predict_proba"):
                                prob = bot.ghost_model.predict_proba(features)[0][1]

                                if (
                                    prob < 0.48
                                ):  # [v118-RELAXED] Umbral bajado de 0.55 a 0.48 para dar aire
                                    bot.log(
                                        f"👻 GHOST ALERT {s}: Probabilidad cayó a {prob:.2f} (Umbral 0.48). Apretando SL a Break Even."
                                    )
                                    previous_ghost_sl = float(t.get("sl") or 0.0)
                                    t["sl"] = t["entry"] * (
                                        1.001 if t["side"] == "BUY" else 0.999
                                    )  # Asegurar fees
                                    _sync_tightened_hard_sl(
                                        bot, s, t, previous_ghost_sl
                                    )
                                    t["ghost_checked"] = (
                                        True  # Solo chequear una vez para no saturar
                                    )
                        except (AttributeError, KeyError, IndexError) as error:
                            if not t.get("ghost_error_logged", False):
                                bot.log(
                                    f"⚠️ GHOST CHECK omitido en {s}: datos/modelo incompleto ({error})"
                                )
                                t["ghost_error_logged"] = True

                    # Shadow/Paper SL by price crossing. This is separate from REAL exchange HARD SL.
                    if (t["side"] == "BUY" and curr <= t["sl"]) or (
                        t["side"] == "SELL" and curr >= t["sl"]
                    ):
                        t["sl_triggered"] = True
                        t["sl_trigger_price"] = curr
                        t["sl_fill_price"] = curr
                        reason = (
                            "HARD_SL_SHADOW"
                            if t.get("is_shadow", False)
                            else "Dynamic SL"
                        )
                        bot.close_trade(s, reason, curr)
                        continue

                    # PRE-HARD SL WARNING: evaluar trailing antes de llegar al Hard SL
                    # max_loss ya fue calculado arriba (antes del exit engine).
                    pre_sl_warning = (
                        max_loss * 0.5
                    )  # -1.5% para REAL, -2.5% para SHADOW
                    if t["pnl"] <= pre_sl_warning and not t.get(
                        "pre_sl_warning_logged", False
                    ):
                        t["pre_sl_warning_logged"] = True
                        bot.log(
                            f"⚠️ PRE-SL WARNING {s}: PnL {t['pnl']:.2f}%\u63a5\u8fd1 Hard SL ({max_loss}%) | "
                            f"forzando evaluaci\u00f3n de trailing/BE"
                        )
                        # Forzar re-evaluaci\u00f3n del exit engine
                        if bool(getattr(Config, "EXIT_ENGINE_V1_ENABLED", True)):
                            snap_ctx = t.get("market_snapshot", {}) or {}
                            current_atr = float(
                                t.get("entry_atr")
                                or snap_ctx.get("atr")
                                or snap_ctx.get("atr_pct", 0.0) * t.get("entry", 0.0)
                                or 0.0
                            )
                            exit_eval = bot.exit_engine.evaluate_exit(
                                trade=t,
                                current_price=curr,
                                current_atr=current_atr,
                            )
                            if bool(exit_eval.get("should_exit", False)):
                                exit_reason = str(
                                    exit_eval.get("reason", "PRE_SL_EXIT")
                                )
                                bot.log(
                                    f"\U0001f6a8 PRE-SL EXIT {s}: {exit_reason} | PnL {t['pnl']:.2f}%"
                                )
                                bot.close_trade(s, exit_reason, curr)
                                continue

                    _handle_tp1(bot, s, t, curr)
                    if bool(getattr(bot, "halt_system_active", False)) or bool(
                        getattr(bot, "integrity_lock_active", False)
                    ):
                        continue

                    # TP2: Cerrar resto a +2% con trailing
                    if (
                        Config.TP2_ENABLED
                        and t.get("tp1_triggered", False)
                        and not t.get("tp2_triggered", False)
                    ):
                        if t["pnl"] >= Config.TP2_LEVEL:
                            bot.log(
                                f"🎯 TP2 HIT: {s} - Cerrando resto @ +{Config.TP2_LEVEL}%"
                            )
                            bot.close_trade(s, f"TP2 ({Config.TP2_LEVEL}%)", curr)
                            continue

                except Exception as e:
                    append_runtime_metric(
                        "guardian_error",
                        {"scope": "symbol", "symbol": s, "error": str(e)[:180]},
                    )
                    bot.log(f"Guardian error en {s}: {e}")

            # Sync wallet más reactivo para parciales (shadow/paper): 1s con parciales, 15s normal
            now_mono = monotonic_now()
            has_partial_pending = any(
                str((t or {}).get("status") or "")
                in {
                    TradeStatus.PARTIAL_FILL.value,
                    TradeStatus.PARTIAL_FILL_PENDING.value,
                }
                for t in snapshot.values()
            )
            wallet_sync_interval = 1.0 if has_partial_pending else 15.0
            if now_mono - last_wallet_sync > wallet_sync_interval:
                bot.sync_wallet()
                last_wallet_sync = now_mono

            # 15s: Trailing pesado
            if now_mono - last_heavy > 15:
                # Usar snapshot ya capturado bajo lock (línea 41)
                # --- OPTIMIZACIÓN VIP: Primero REALES, luego SHADOW ---
                # Esto evita que el procesamiento de 30 trades shadow bloquee la protección de tu dinero real.
                sorted_trades = sorted(
                    list(snapshot.keys()),
                    key=lambda k: snapshot.get(k, {}).get("is_shadow", True),
                )

                for s in sorted_trades:
                    t = snapshot.get(s)
                    if not t or not t.get("trailing_active"):
                        continue

                    # === [MEJORADO v118] TRAILING STOP DINÁMICO ===
                    # Si TP1 ya fue ejecutado, usar trailing más agresivo
                    if Config.TRAIL_AFTER_TP1 and t.get("tp1_triggered", False):
                        # Trailing más agresivo después del TP1
                        trail_distance = Config.TRAIL_ENTRY_OFFSET  # 0.5%
                        if t["pnl"] >= Config.TP2_LEVEL:
                            trail_distance = 1.0  # [v118-OPTIMIZED] Subido de 0.3 a 1.0 para evitar asfixia post-TP1
                    else:
                        # Trailing normal basado en ATR
                        try:
                            df_main = bot.data_service.fetch_and_update_data(s, "1h")
                            if df_main is None or df_main.empty:
                                continue
                            atr = df_main.ta.atr(length=14).iloc[-1]
                            # FIX: Multiplicar por LEVERAGE para comparar peras con peras (PnL vs Distancia)
                            leverage_ref = 5  # Referencia estándar
                            dist = (
                                (atr / t["entry"])
                                * 100
                                * Config.TRAILING_ATR_MULTIPLIER
                                * leverage_ref
                            )
                            trail_distance = dist
                        except Exception:
                            trail_distance = Config.TRAILING_ACTIVATION_PNL

                    # Usamos Config.TRAILING_ACTIVATION_PNL para consistencia
                    effective_pullback = Config.TRAILING_BREAKEVEN_PULLBACK
                    if regime == "RANGE":
                        effective_pullback *= float(
                            getattr(Config, "EXIT_RANGE_BREAKEVEN_PULLBACK_MULT", 2.0)
                        )
                    effective_activation = Config.TRAILING_ACTIVATION_PNL
                    if regime == "RANGE":
                        effective_activation *= float(
                            getattr(Config, "EXIT_RANGE_ACTIVATION_MULT", 1.5)
                        )
                    if (
                        t["pnl"] <= (t.get("peak_pnl", 0) - trail_distance)
                        and t["pnl"] > effective_activation
                    ):
                        bot.close_trade(s, "Trailing (ATR)", t["last_price"])
                    # NUEVO: Protección de breakeven para trades con buen profit
                    if t["pnl"] > Config.TRAILING_BREAKEVEN_PNL and t["pnl"] <= (
                        t.get("peak_pnl", 0) - effective_pullback
                    ):
                        bot.close_trade(
                            s,
                            "Trailing (Breakeven Protection)",
                            t["last_price"],
                        )
                last_heavy = now_mono

        except Exception as e:
            append_runtime_metric(
                "guardian_error",
                {"scope": "loop", "error": str(e)[:180]},
            )
            bot.log(f"Err Guardián: {e}")

        # MODULACIÓN DE FRECUENCIA v118: 0.1s para dominio < 500ms (trades activos), 2s tranquilo
        sleep_for = 0.1 if snapshot else 2.0
        work_s = max(time.perf_counter() - loop_started, 0.0)
        bot._guardian_stats["loops"] += 1
        bot._guardian_stats["work_s"] += work_s
        bot._guardian_stats["sleep_s"] += sleep_for
        time.sleep(sleep_for)
