from __future__ import annotations

import importlib.util
import math
import time
from contextlib import nullcontext
from datetime import datetime
from typing import Any

from config import Config
from core.execution_telemetry import append_execution_event
from core.risk_policy import evaluate_entry_risk_decision, record_risk_decision
from core.runtime_metrics import append_runtime_metric
from core.symbol_utils import normalize_position_symbol
from core.time_utils import parse_datetime_utc
from core.trade_state import open_trade_statuses
from tools.learning import shadow_logger
from tools.notifier import send_telegram_msg

SIMULATED_WALLET_META_KEY = "simulated_wallet_state_v1"

# Default documentado de `Config.EXIT_RECOVERY_GAP_MINUTES` (S6). Se repite aqui
# como red de seguridad: si la config llega corrupta no puede servir de fallback.
EXIT_RECOVERY_GAP_FALLBACK_MINUTES = 30.0

# Suelo del umbral de hueco (T8/R3-threshold-no-floor). Un valor positivo pero
# diminuto (0.5 min) hace que cada tick del guardian supere el umbral: el offset
# crece en cada tick, time-decay y flat-vol quedan desarmados para siempre y la DB
# se escribe en cada tick. 5 minutos queda muy por encima del ritmo del loop, asi
# que ninguna misconfiguracion plausible (0.5, 1, 2 min) puede cruzar el suelo.
EXIT_RECOVERY_GAP_MIN_MINUTES = 5.0

# Avisos de saneado ya emitidos: el umbral se sanea en el punto de comparacion
# (una vez por tick), pero el aviso tiene que ser exactamente uno (T8/R1).
_RECOVERY_GAP_WARNED: set[tuple[str, str]] = set()

# Origen de la proteccion de un trade abierto (S3). El prefijo es el id falso que
# usa la ejecucion simulada en `core/execution_adapters.py`.
SL_PROTECTION_EXCHANGE = "EXCHANGE"
SL_PROTECTION_PROCESS = "PROCESS"
SL_PROTECTION_UNVERIFIED = "UNVERIFIED"
SL_PROTECTION_NONE = "NONE"
SHADOW_SL_ID_PREFIX = "shadow-sl-"


def _module_available(module_name: str) -> bool:
    return importlib.util.find_spec(module_name) is not None


def _clamp_leverage_1_to_10(raw_leverage) -> int:
    try:
        lev = int(float(raw_leverage))
    except (TypeError, ValueError):
        lev = 10
    return max(1, min(lev, 10))


def _emergency_close_verify_flat(bot, symbol: str) -> bool:
    fetch_positions = getattr(getattr(bot, "execution", None), "fetch_positions", None)
    if not callable(fetch_positions):
        return False
    positions = fetch_positions() or []
    for pos in positions:
        if not isinstance(pos, dict):
            continue
        if normalize_position_symbol(pos.get("symbol", "")) != symbol:
            continue
        contracts = pos.get("contracts")
        if contracts is None:
            contracts = (pos.get("info") or {}).get("positionAmt", 0)
        if abs(float(contracts or 0.0)) > 0.0:
            return False
    return True


def _emergency_market_close(
    bot,
    symbol: str,
    side: str,
    amount: float,
    verify_flat: bool,
    persist_state: bool,
    halt_on_failure: bool,
    trade: dict | None = None,
    sl_error: str | None = None,
    append_event_fn=None,
    send_telegram_fn=None,
) -> tuple[bool, dict]:
    started = time.perf_counter()
    close_ok = False
    last_close_error = ""
    result = {
        "ttr_seconds": 0.0,
        "last_error": "",
        "close_ok": False,
    }

    exit_side = "SELL" if str(side).upper() == "BUY" else "BUY"
    hedge_position_side = (
        ("LONG" if str(side).upper() == "BUY" else "SHORT")
        if bool(getattr(bot, "is_hedge_mode", False))
        else None
    )
    emergency_params = (
        {"positionSide": hedge_position_side} if hedge_position_side else None
    )

    def _close_result_confirmed(order_result) -> bool:
        if verify_flat:
            return _emergency_close_verify_flat(bot, symbol)
        if not isinstance(order_result, dict):
            return bool(order_result)
        exit_state = str(order_result.get("exit_state") or "").upper()
        status = str(order_result.get("status") or "").lower()
        if exit_state == "FILLED" or status in {"closed", "filled"}:
            return True
        return False

    if persist_state and trade:
        trade["status"] = "CLOSING_INITIATED"
        trade["closing_in_progress"] = True
        with bot.db_lock:
            bot.brain.save_active_trade_state(symbol, trade)

    for attempt in range(1, 4):
        try:
            close_result = bot.execution.close_position(
                symbol,
                side,
                amount,
                position_side=hedge_position_side,
            )
            if _close_result_confirmed(close_result):
                close_ok = True
                break
            last_close_error = "close order not confirmed flat"
            bot.log(
                f"⚠️ EMERGENCY_CLOSE {symbol}: cierre no confirmado, exposición sigue abierta"
            )
        except Exception as close_error:
            last_close_error = str(close_error)
            bot.log(
                f"⚠️ EMERGENCY_CLOSE intento {attempt}/3 (chase limit) fallido en {symbol}: {close_error}"
            )
            if attempt < 3:
                time.sleep(2 ** (attempt - 1))

    if not close_ok:
        for attempt in range(1, 3):
            try:
                bot.log(f"🧯 EMERGENCY_CLOSE intento MARKET {attempt}/2 en {symbol}")
                market_result = bot.execution.create_reduce_only_market_order(
                    symbol, exit_side, amount, params=emergency_params
                )
                if _close_result_confirmed(market_result):
                    close_ok = True
                    break
                last_close_error = "market close not confirmed flat"
            except Exception as close_error:
                last_close_error = str(close_error)
                bot.log(
                    f"⚠️ EMERGENCY_CLOSE intento MARKET {attempt}/2 fallido en {symbol}: {close_error}"
                )
                if attempt < 3:
                    time.sleep(2 ** (attempt - 1))

    ttr = time.perf_counter() - started
    result["ttr_seconds"] = round(ttr, 6)
    result["last_error"] = last_close_error
    result["close_ok"] = close_ok

    _append_event = append_event_fn if append_event_fn else append_execution_event
    _send_tg = send_telegram_fn if send_telegram_fn else send_telegram_msg

    if close_ok and persist_state and trade:
        trade_key = str(trade.get("trade_key") or symbol)
        with bot.db_lock:
            bot.brain.save_error_snapshot(
                symbol,
                "EMERGENCY_CLOSE_NO_VALID_SL",
                {"sl_error": str(sl_error)[:200] if sl_error else ""},
            )
            bot.brain.delete_active_trade_state(trade_key)
        _append_event(
            bot,
            "EMERGENCY_CLOSE_EXECUTED",
            {
                "symbol": symbol,
                "ttr_seconds": round(ttr, 6),
                "sl_error": str(sl_error)[:180] if sl_error else "",
            },
        )
        with bot.lock:
            if trade_key in bot.active_trades:
                del bot.active_trades[trade_key]
        bot.log(
            f"🧯 EMERGENCY CLOSE {symbol}: SL inválido por gap, cierre MARKET ejecutado"
        )

    if not close_ok and halt_on_failure:
        bot.is_paused = True
        bot.integrity_lock_active = True
        setattr(bot, "halt_system_active", True)
        if trade:
            trade_key = str(trade.get("trade_key") or symbol)
            trade["status"] = "EMERGENCY_CLOSE_PENDING"
            trade["closing_in_progress"] = True
            with bot.db_lock:
                bot.brain.save_active_trade_state(trade_key, trade)
        bot.log(
            f"☢️ FALLO CRÍTICO {symbol}: no se pudo adjuntar SL ni cerrar por mercado tras 3 intentos."
        )
        _append_event(
            bot,
            "EMERGENCY_CLOSE_FAILED_HALT",
            {
                "symbol": symbol,
                "sl_error": str(sl_error)[:180] if sl_error else "",
                "close_error": last_close_error[:180],
            },
        )
        try:
            _send_tg(
                "🚨 *FALLO CRÍTICO DE PROTECCIÓN*\n"
                f"Símbolo: {symbol}\n"
                "No fue posible adjuntar HARD SL ni ejecutar Emergency Close tras 3 intentos.\n"
                f"Error SL: {str(sl_error)[:180] if sl_error else 'N/A'}\n"
                f"Error Close: {last_close_error[:180]}\n"
                "🛑 Sistema en HALT manual. No se abrirán nuevas posiciones hasta intervención humana."
            )
        except Exception:
            bot.log(
                f"🚨 ALERTA LOCAL: no se pudo enviar notificación Telegram de HALT para {symbol}."
            )

    return close_ok, result


def _fail_safe_close_when_sl_missing(
    bot, symbol: str, side: str, amount: float
) -> bool:
    close_ok, _result = _emergency_market_close(
        bot=bot,
        symbol=symbol,
        side=side,
        amount=amount,
        verify_flat=True,
        persist_state=False,
        halt_on_failure=False,
    )
    return close_ok


def _validate_entry_preconditions(bot, symbol: str, is_shadow: bool) -> str | None:
    existing_state = (getattr(bot, "active_trades", {}) or {}).get(symbol)
    decision = evaluate_entry_risk_decision(
        bot,
        symbol,
        is_shadow,
        existing_state=existing_state,
        is_trading_halted_fn=shadow_logger.is_trading_halted,
    )
    if decision:
        record_risk_decision(bot, decision, symbol=symbol, is_shadow=is_shadow)
        bot.log(decision.log_message)
        return decision.reason

    return None


def _validate_symbol_entry(bot, symbol: str, is_shadow: bool) -> str | None:
    symbol_base = symbol.split("/")[0]
    controls = bot._load_runtime_symbol_controls()
    if symbol_base in controls.get("blocked", set()):
        bot.log(f"🧱 BLOQUEADO por matriz táctica: {symbol}")
        return "SYMBOL_BLOCKED_MATRIX"

    if not is_shadow:
        execution = getattr(bot, "execution", None)
        is_quarantined = getattr(execution, "is_symbol_quarantined", None)
        get_remaining = getattr(
            execution, "get_symbol_quarantine_remaining_seconds", None
        )
        if callable(is_quarantined) and is_quarantined(symbol):
            remaining_s = int(get_remaining(symbol) if callable(get_remaining) else 0)
            bot.log(
                f"🚫 SYMBOL_QUARANTINE_ACTIVE {symbol}: bloqueada apertura real por degradación cancel_all ({remaining_s}s restantes)."
            )
            return "SYMBOL_QUARANTINED"

    return None


def exit_pnl_policy(trade: dict[str, Any]) -> tuple[bool, float]:
    """Return the PnL basis and hard-SL floor together, preserving legacy modes."""
    is_shadow = bool(trade.get("is_shadow", False))
    simulated = is_shadow or bool(trade.get("simulated_real", False))
    mirror_real = simulated and Config.SHADOW_MIRROR_REAL_EXITS
    # Legacy simulated PAPER uses margin PnL but the REAL hard-SL threshold.
    hard_sl_percent = (
        Config.SHADOW_HARD_SL_PERCENT
        if is_shadow and not mirror_real
        else Config.REAL_HARD_SL_PERCENT
    )
    return simulated and not mirror_real, hard_sl_percent


def exit_clock_offset_minutes(trade: dict[str, Any]) -> float:
    """Minutos en que el bot no observo el trade (S1/S7, un unico escalar)."""
    try:
        offset = float(trade.get("clock_offset_minutes") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(offset) or offset < 0.0:
        return 0.0
    return offset


def exit_recovery_gap_minutes(trade: dict[str, Any]) -> float:
    """Minutos del ultimo hueco de monitoreo registrado en el trade (S2)."""
    try:
        gap = float(trade.get("recovery_gap_minutes") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(gap) or gap < 0.0:
        return 0.0
    return gap


def exit_recovery_gap_at(trade: dict[str, Any]) -> str | None:
    """Timestamp ISO del ultimo hueco registrado, o None si falta/corrupto (S4)."""
    raw = trade.get("recovery_gap_at")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return raw


def _normalized_order_id(raw: Any) -> str | None:
    """Id de orden como texto no vacio; cualquier otra cosa se descarta."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        raw = str(raw)
    if not isinstance(raw, str):
        return None
    raw = raw.strip()
    return raw or None


def _usable_stop_price(value: Any) -> float:
    """Precio de stop con sentido, o 0.0 si falta o es corrupto."""
    try:
        price = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(price) or price <= 0.0:
        return 0.0
    return price


def sl_exchange_order_id(trade: dict[str, Any]) -> str | None:
    """Id de la orden de stop en el exchange, saneado para el snapshot (S3)."""
    return _normalized_order_id(trade.get("sl_exchange_order_id"))


def sl_protection_source(trade: dict[str, Any]) -> str:
    """Donde vive el stop del trade: EXCHANGE, PROCESS, UNVERIFIED o NONE (S3).

    El id solo no alcanza: la ejecucion SHADOW/PAPER falsifica
    `sl_exchange_order_id` como `shadow-sl-<hex>`, asi que el modo manda y el id
    solo confirma. Un trade sin stop usable no expone ninguna proteccion.

    PROCESS y UNVERIFIED no son lo mismo y no deben mezclarse: PROCESS es una
    simulacion (SHADOW/PAPER), donde el chequeo en proceso es lo esperado;
    UNVERIFIED es un modo real con stop local pero sin orden confirmada en el
    exchange, o sea un incidente. Solo EXCHANGE sobrevive a que el proceso se
    apague.
    """
    exchange_id = sl_exchange_order_id(trade)
    client_id = _normalized_order_id(trade.get("sl_client_order_id"))
    has_stop = bool(
        exchange_id
        or client_id
        or _usable_stop_price(trade.get("sl"))
        or _usable_stop_price(trade.get("hard_sl_price"))
    )
    if not has_stop:
        return SL_PROTECTION_NONE
    simulated = bool(
        trade.get("is_shadow", False)
        or Config.PAPER_MODE
        or str(exchange_id or "").startswith(SHADOW_SL_ID_PREFIX)
        or str(client_id or "").startswith(SHADOW_SL_ID_PREFIX)
    )
    if simulated:
        return SL_PROTECTION_PROCESS
    if exchange_id:
        return SL_PROTECTION_EXCHANGE
    return SL_PROTECTION_UNVERIFIED


def _warn_recovery_gap_threshold(configured: Any, used: float, reason: str) -> None:
    """Aviso visible y unico cuando el umbral configurado se sustituye o sube.

    El saneado ocurre en el punto de comparacion, o sea en cada tick del guardian;
    el aviso se emite una sola vez por valor y motivo para no inundar el log pero
    para que nadie se entere tarde de que `EXIT_RECOVERY_GAP_MINUTES` no se respeta.
    """
    key = (f"{type(configured).__name__}:{configured!r}", reason)
    if key in _RECOVERY_GAP_WARNED:
        return
    _RECOVERY_GAP_WARNED.add(key)
    message = (
        f"⚠️ EXIT_RECOVERY_GAP_MINUTES={configured!r} {reason}; "
        f"usando {float(used):.1f} min (default documentado "
        f"{EXIT_RECOVERY_GAP_FALLBACK_MINUTES:.0f} min, suelo "
        f"{EXIT_RECOVERY_GAP_MIN_MINUTES:.0f} min)"
    )
    print(message, flush=True)
    append_runtime_metric(
        "config_sanitized",
        {
            "key": "EXIT_RECOVERY_GAP_MINUTES",
            "configured": repr(configured)[:80],
            "used": float(used),
            "reason": reason,
        },
    )


def exit_recovery_gap_threshold_minutes(configured: Any) -> float:
    """Umbral saneado para distinguir un hueco de un tick normal (S6/T7/T8).

    Un umbral no numerico, no finito o <= 0 convertiria todo tick normal en un
    hueco: el offset creceria sin control y time-decay/flat-vol quedarian
    desactivados para siempre. En ese caso se usa el default documentado de la
    configuracion (30 min, el mismo de `EXIT_RECOVERY_GAP_MINUTES`). Un valor
    positivo pero por debajo de `EXIT_RECOVERY_GAP_MIN_MINUTES` produce el mismo
    dano, asi que se sube al suelo. Ambas sustituciones avisan una sola vez.
    """
    try:
        threshold = float(configured)
    except (TypeError, ValueError):
        _warn_recovery_gap_threshold(
            configured, EXIT_RECOVERY_GAP_FALLBACK_MINUTES, "no es numerico"
        )
        return EXIT_RECOVERY_GAP_FALLBACK_MINUTES
    if not math.isfinite(threshold) or threshold <= 0.0:
        _warn_recovery_gap_threshold(
            configured, EXIT_RECOVERY_GAP_FALLBACK_MINUTES, "no es positivo y finito"
        )
        return EXIT_RECOVERY_GAP_FALLBACK_MINUTES
    if threshold < EXIT_RECOVERY_GAP_MIN_MINUTES:
        _warn_recovery_gap_threshold(
            configured, EXIT_RECOVERY_GAP_MIN_MINUTES, "esta por debajo del suelo"
        )
        return EXIT_RECOVERY_GAP_MIN_MINUTES
    return threshold


def exit_recovery_gap_is_current(
    trade: dict[str, Any],
    threshold_minutes: Any = None,
) -> bool:
    """True solo mientras el ultimo hueco pueda explicar este cierre (S2/T8).

    `recovery_gap_minutes` se escribia al detectar el hueco y nunca se limpiaba ni
    envejecia, asi que dias despues cualquier HARD_SL/UNKNOWN se renombraba a
    `RECOVERY_GAP` aunque el trade hubiera estado observado sin interrupcion hasta
    el cierre. La etiqueta de recuperacion se acota a la ventana de observacion
    posterior al hueco: si el trade acumulo mas de un umbral de tiempo observado
    desde el hueco, el cierre ya no es consecuencia de la recuperacion.

    La referencia es `last_guardian_check` (ultima vez que el bot miro el trade),
    no el reloj de pared: un segundo apagado no se convierte en observacion. Y como
    `recovery_gap_at` se reescribe en cada hueco, entre ese sello y la ultima
    observacion no existe ningun otro hueco: la diferencia entre ambos sellos es
    exactamente el tiempo observado posterior al hueco.

    Sin sello de observacion interpretable (`last_guardian_check` ausente, vacio o
    corrupto, `recovery_gap_at` corrupto o de una version previa) se conserva la
    etiqueta: fallar del lado de marcar el contexto de recuperacion es seguro, y el
    heuristico legacy de staleness sigue cubriendo el resto. La referencia nunca
    cae al reloj de pared, porque entonces el apagado del proceso -justo el suceso
    que la etiqueta describe- caducaria la etiqueta.
    """
    if exit_recovery_gap_minutes(trade) <= 0.0:
        return False
    gap_raw = exit_recovery_gap_at(trade)
    if gap_raw is None:
        return True
    try:
        gap_dt = parse_datetime_utc(gap_raw)
    except (TypeError, ValueError):
        return True
    reference_raw = trade.get("last_guardian_check")
    if reference_raw is None or reference_raw == "":
        return True
    try:
        reference_dt = parse_datetime_utc(reference_raw)
    except (TypeError, ValueError):
        return True
    observed_since_gap = (reference_dt - gap_dt).total_seconds() / 60.0
    if observed_since_gap < 0.0:
        observed_since_gap = 0.0
    threshold = exit_recovery_gap_threshold_minutes(
        Config.EXIT_RECOVERY_GAP_MINUTES
        if threshold_minutes is None
        else threshold_minutes
    )
    return observed_since_gap <= threshold


def _calculate_pnl_and_metrics(
    trade: dict[str, Any],
    exit_price: float,
    fees: float,
    side: str,
) -> dict[str, Any]:
    amt = float(trade["amount"])
    percent_on_margin, _ = exit_pnl_policy(trade)
    pnl_core = _calculate_trade_pnl(
        side=side,
        entry_price=float(trade["entry"]),
        exit_price=float(exit_price),
        amount=amt,
        leverage=trade.get("leverage", 1),
        fee_usd=float(fees or 0.0),
        margin_used=trade.get("margin_used"),
        percent_on_margin=percent_on_margin,
    )
    pnl_bruto_usd = pnl_core["gross_usd"]
    pnl_neto_usd = pnl_core["net_usd"]
    pnl_neto_percent = pnl_core["net_pct"]

    entry_price = trade["entry"]
    mae_price = trade.get("mae_price", entry_price)
    mfe_price = trade.get("mfe_price", entry_price)

    if side == "BUY":
        mae_percent = (
            ((entry_price - mae_price) / entry_price) * 100 if mae_price else 0
        )
        mfe_percent = (
            ((mfe_price - entry_price) / entry_price) * 100 if mfe_price else 0
        )
    else:
        mae_percent = (
            ((mae_price - entry_price) / entry_price) * 100 if mae_price else 0
        )
        mfe_percent = (
            ((entry_price - mfe_price) / entry_price) * 100 if mfe_price else 0
        )

    # Defensa: MAE y MFE nunca pueden ser negativos por definicion
    mae_percent = max(0.0, float(mae_percent or 0.0))
    mfe_percent = max(0.0, float(mfe_percent or 0.0))

    return {
        "amt": amt,
        "pnl_bruto_usd": pnl_bruto_usd,
        "pnl_neto_usd": pnl_neto_usd,
        "pnl_neto_percent": pnl_neto_percent,
        "mae_percent": mae_percent,
        "mfe_percent": mfe_percent,
    }


def _calculate_margin_used(notional_usd: float, leverage: int | float) -> float:
    lev = _clamp_leverage_1_to_10(leverage)
    return float(notional_usd or 0.0) / max(1, lev)


def restore_simulated_available_balance(bot) -> float:
    balance = float(getattr(bot, "balance", 0.0) or 0.0)
    reserved_margin = 0.0
    for trade in (getattr(bot, "active_trades", {}) or {}).values():
        if not isinstance(trade, dict):
            continue
        if not (trade.get("is_shadow", False) or trade.get("simulated_real", False)):
            continue
        if trade.get("margin_released", False):
            continue
        reserved_margin += max(0.0, float(trade.get("margin_used") or 0.0))
    available = max(0.0, balance - reserved_margin)
    bot.available_balance = available
    bot._simulated_wallet_initialized = True
    return available


def restore_simulated_wallet_state(bot) -> bool:
    brain = getattr(bot, "brain", None)
    getter = getattr(brain, "get_metadata_json_strict", None)
    if not callable(getter):
        getter = getattr(brain, "get_metadata_json", None)
    if not callable(getter):
        return False
    state = getter(SIMULATED_WALLET_META_KEY, default=None)
    if state is None:
        return False
    if not isinstance(state, dict):
        raise RuntimeError("SIMULATED_WALLET_STATE_INVALID: expected object")
    try:
        balance = float(state["balance"])
        daily_initial_balance = float(state["daily_initial_balance"])
    except (KeyError, TypeError, ValueError):
        raise RuntimeError(
            "SIMULATED_WALLET_STATE_INVALID: missing numeric fields"
        ) from None
    if not math.isfinite(balance) or balance < 0.0:
        raise RuntimeError("SIMULATED_WALLET_STATE_INVALID: invalid balance")
    if not math.isfinite(daily_initial_balance) or daily_initial_balance < 0.0:
        raise RuntimeError("SIMULATED_WALLET_STATE_INVALID: invalid daily baseline")
    bot.balance = balance
    bot.daily_initial_balance = daily_initial_balance
    restore_simulated_available_balance(bot)
    return True


def persist_simulated_wallet_state(bot) -> bool:
    setter = getattr(getattr(bot, "brain", None), "set_metadata_json", None)
    if not callable(setter):
        return True
    state = {
        "balance": float(getattr(bot, "balance", 0.0) or 0.0),
        "daily_initial_balance": float(
            getattr(bot, "daily_initial_balance", 0.0) or 0.0
        ),
    }
    db_lock = getattr(bot, "db_lock", None)
    ctx = db_lock if db_lock is not None else nullcontext()
    try:
        with ctx:
            persisted = setter(SIMULATED_WALLET_META_KEY, state)
        if persisted is False:
            raise RuntimeError("metadata write returned false")
        return True
    except Exception as error:
        logger = getattr(bot, "log", None)
        if callable(logger):
            logger(f"⚠️ Error persistiendo wallet simulado: {error}")
        return False


def _calculate_trade_pnl(
    *,
    side: str,
    entry_price: float,
    exit_price: float,
    amount: float,
    leverage: int | float = 1,
    fee_usd: float = 0.0,
    fee_rate: float | None = None,
    margin_used: float | None = None,
    percent_on_margin: bool = False,
) -> dict[str, float]:
    entry = float(entry_price or 0.0)
    exit_val = float(exit_price or 0.0)
    qty = float(amount or 0.0)
    lev = _clamp_leverage_1_to_10(leverage)
    notional = entry * qty
    gross_usd = (exit_val - entry) * qty
    if str(side or "BUY").upper() == "SELL":
        gross_usd *= -1

    if fee_rate is not None:
        fee_total = (entry * qty * float(fee_rate or 0.0)) + (
            exit_val * qty * float(fee_rate or 0.0)
        )
    else:
        fee_total = float(fee_usd or 0.0)

    net_usd = gross_usd - fee_total
    pct_base = float(margin_used or 0.0) if percent_on_margin else notional
    if percent_on_margin and pct_base <= 0.0:
        pct_base = _calculate_margin_used(notional, lev)
    gross_pct = (gross_usd / pct_base) * 100.0 if pct_base > 0 else 0.0
    net_pct = (net_usd / pct_base) * 100.0 if pct_base > 0 else 0.0
    return {
        "gross_usd": gross_usd,
        "net_usd": net_usd,
        "gross_pct": gross_pct,
        "net_pct": net_pct,
        "fee_usd": fee_total,
        "notional_usd": notional,
        "margin_used": pct_base
        if percent_on_margin
        else _calculate_margin_used(notional, lev),
    }


def _reserve_simulated_margin(bot, trade: dict[str, Any]) -> tuple[bool, str]:
    margin_used = float(trade.get("margin_used") or 0.0)
    if margin_used <= 0.0:
        return True, "NO_MARGIN_REQUIRED"
    balance_lock = getattr(bot, "balance_lock", None)
    ctx = balance_lock if balance_lock is not None else nullcontext()
    with ctx:
        available = float(getattr(bot, "available_balance", 0.0) or 0.0)
        if available + 1e-9 < margin_used:
            return (
                False,
                f"SIM_BALANCE_INSUFFICIENT available=${available:.2f} margin=${margin_used:.2f}",
            )
        bot.available_balance = available - margin_used
    trade["margin_reserved"] = True
    trade["margin_released"] = False
    return True, "RESERVED"


def _release_simulated_margin(bot, trade: dict[str, Any], pnl_usd: float) -> bool:
    if not (trade.get("is_shadow", False) or trade.get("simulated_real", False)):
        return False
    if trade.get("margin_released", False):
        return False
    balance_lock = getattr(bot, "balance_lock", None)
    ctx = balance_lock if balance_lock is not None else nullcontext()
    with ctx:
        if trade.get("margin_released", False):
            return False
        margin_used = float(trade.get("margin_used") or 0.0)
        old_balance = float(getattr(bot, "balance", 0.0) or 0.0)
        old_available = float(getattr(bot, "available_balance", 0.0) or 0.0)
        bot.balance = float(getattr(bot, "balance", 0.0) or 0.0) + float(pnl_usd or 0.0)
        bot.available_balance = (
            float(getattr(bot, "available_balance", 0.0) or 0.0)
            + margin_used
            + float(pnl_usd or 0.0)
        )
        trade["margin_released"] = True
        wallet_state = {
            "balance": float(bot.balance),
            "daily_initial_balance": float(
                getattr(bot, "daily_initial_balance", 0.0) or 0.0
            ),
        }
        trade_key = str(trade.get("trade_key") or "")
        settler = getattr(
            getattr(bot, "brain", None), "settle_simulated_trade_wallet", None
        )
        if trade_key and callable(settler):
            db_lock = getattr(bot, "db_lock", None)
            db_ctx = db_lock if db_lock is not None else nullcontext()
            try:
                with db_ctx:
                    persisted = bool(
                        settler(trade_key, SIMULATED_WALLET_META_KEY, wallet_state)
                    )
            except Exception:
                persisted = False
        else:
            persisted = persist_simulated_wallet_state(bot)
        if not persisted:
            bot.balance = old_balance
            bot.available_balance = old_available
            trade["margin_released"] = False
            raise RuntimeError("SIMULATED_WALLET_SETTLEMENT_FAILED")
    return True


def _safe_log_signal_alert(bot, **kwargs) -> None:
    brain = getattr(bot, "brain", None)
    method = getattr(brain, "log_signal_alert", None)
    lock = getattr(bot, "db_lock", None)
    if not callable(method):
        return
    with lock or nullcontext():
        method(**kwargs)


def _safe_update_signal_alert_status(bot, entry_client_order_id, status) -> None:
    brain = getattr(bot, "brain", None)
    method = getattr(brain, "update_signal_alert_status", None)
    lock = getattr(bot, "db_lock", None)
    if not callable(method):
        return
    with lock or nullcontext():
        method(entry_client_order_id, status)


def _order_looks_filled(order: dict) -> bool:
    if not isinstance(order, dict):
        return False
    status = str(
        order.get("status") or (order.get("info") or {}).get("status") or ""
    ).lower()
    return status in {"closed", "filled"}


def _exchange_position_is_flat(bot, symbol: str, side: str | None = None) -> bool:
    fetch_positions = getattr(getattr(bot, "execution", None), "fetch_positions", None)
    if not callable(fetch_positions):
        raise RuntimeError(
            "No se puede confirmar exposición cero: fetch_positions no disponible"
        )

    positions = fetch_positions() or []
    for pos in positions:
        if not isinstance(pos, dict):
            continue
        if normalize_position_symbol(pos.get("symbol", "")) != symbol:
            continue
        if side:
            raw_side = str(pos.get("side") or "").lower()
            if raw_side in {"long", "short"}:
                pos_side = "BUY" if raw_side == "long" else "SELL"
            else:
                raw_amt = float((pos.get("info") or {}).get("positionAmt", 0) or 0)
                pos_side = "BUY" if raw_amt > 0 else "SELL"
            if pos_side != str(side).upper():
                continue
        contracts = pos.get("contracts")
        if contracts is None:
            contracts = (pos.get("info") or {}).get("positionAmt", 0)
        if abs(float(contracts or 0.0)) > 0.0:
            return False
    return True


def _sanitize_context(bot, context):
    data_service = getattr(bot, "data_service", None)
    sanitizer = getattr(data_service, "sanitize_context", None)
    if callable(sanitizer):
        return sanitizer(context)
    if isinstance(context, dict):
        return dict(context)
    return {}


def _get_local_open_trade_counts(bot):
    """
    Conteo local de trades abiertos (solo para PAPER_MODE).

    FALLBACK POLICY (conservadora):
    Si falla la lectura de active_trades o estados persistidos,
    retornamos los MAXIMOS permitidos. Esto es fail-closed intencional:
    si no sabemos el estado real, evitamos abrir nuevas posiciones
    que podrian causar sobreexposicion.
    """
    open_statuses = open_trade_statuses()
    states = {}
    try:
        states.update(getattr(bot, "active_trades", {}) or {})
    except Exception as error:
        logger = getattr(bot, "log", None)
        if callable(logger):
            logger(f"🛑 No se pudo leer active_trades local para conteo: {error}")
        return int(getattr(Config, "MAX_OPEN_TRADES", 1)), int(
            getattr(Config, "MAX_SHADOW_TRADES", 0)
        )

    brain = getattr(bot, "brain", None)
    loader = getattr(brain, "load_active_trade_states", None)
    if callable(loader):
        try:
            for symbol, state in (loader() or {}).items():
                states.setdefault(symbol, state)
        except Exception as error:
            logger = getattr(bot, "log", None)
            if callable(logger):
                logger(f"🛑 No se pudo cargar estado persistido para conteo: {error}")
            return int(getattr(Config, "MAX_OPEN_TRADES", 1)), int(
                getattr(Config, "MAX_SHADOW_TRADES", 0)
            )

    num_real = 0
    num_shadow = 0
    for state in states.values():
        if not isinstance(state, dict):
            continue
        status = str(state.get("status") or "").upper()
        if status not in open_statuses:
            continue
        if bool(state.get("is_shadow", False)):
            num_shadow += 1
        else:
            num_real += 1
    return num_real, num_shadow
