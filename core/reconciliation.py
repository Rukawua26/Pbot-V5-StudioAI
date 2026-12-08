import hashlib
import logging
import math
import traceback

from config import Config
from core.config.operational import OperationalConfig
from core.execution_safety import (
    hard_sl_ack_looks_valid,
    price_tick_for_symbol,
    sl_side_for_trade_side,
)
from core.execution_telemetry import append_execution_event
from core.symbol_utils import normalize_position_symbol
from core.time_utils import parse_datetime_utc, utc_now, utc_now_iso
from core.trade_helpers import restore_simulated_available_balance
from core.trade_keys import make_trade_key, normalize_trade_side
from core.trade_state import TradeStatus
from tools.notifier import send_telegram_msg

logger = logging.getLogger(__name__)

PENDING_SEND_STALE_SECONDS = 30

# Prefixes cortos para cada tipo de orden (2 caracteres cada uno)
_ENTRY_PFIX = "E_"
_SL_PFIX = "S_"
_TP_PFIX = "T_"
_MAX_BINANCE_ID_LEN = 36
_MAX_SAFE_ID_LEN = 32  # Margen de 4 caracteres para emergencias


def _make_hash(seed: str, length: int) -> str:
    """Genera un hex digest truncado de longitud fija."""
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:length]


def generate_order_ids(
    symbol: str, side: str, signal_ts: float, instance_id: str
) -> tuple[str, str, str]:
    """Genera IDs para entry, SL y TP desde una semilla común.

    Formato: {prefijo}{hash_truncado}
    - Entry: E_{20 chars} = 22 caracteres
    - SL: S_{20 chars} = 22 caracteres
    - TP: T_{20 chars} = 22 caracteres

    Todos son deterministas, trazables y <= _MAX_SAFE_ID_LEN.
    """
    base_seed = f"{signal_ts:.6f}|{symbol}|{side}|{instance_id}"
    hash_len = 20  # 2 (prefijo) + 1 (separador implícito en prefijo) + 20 = 23 máximo

    entry_hash = _make_hash(f"{base_seed}|entry", hash_len)
    sl_hash = _make_hash(f"{base_seed}|sl", hash_len)
    tp_hash = _make_hash(f"{base_seed}|tp", hash_len)

    entry_id = f"{_ENTRY_PFIX}{entry_hash}"
    sl_id = f"{_SL_PFIX}{sl_hash}"
    tp_id = f"{_TP_PFIX}{tp_hash}"

    # Validación estructural
    for name, val in [("entry", entry_id), ("sl", sl_id), ("tp", tp_id)]:
        if len(val) > _MAX_SAFE_ID_LEN:
            raise ValueError(
                f"CRITICAL: {name} ID '{val}' exceeds {_MAX_SAFE_ID_LEN} chars limit. "
                f"Length: {len(val)}"
            )
        if len(val) > _MAX_BINANCE_ID_LEN:
            raise ValueError(
                f"CRITICAL: {name} ID '{val}' exceeds Binance 36 chars limit. Length: {len(val)}"
            )

    return entry_id, sl_id, tp_id


def validate_binance_limits(order_id: str) -> None:
    """Valida que el ID cumpla con los límites de Binance.

    Raises:
        ValueError: Si el ID excede 36 caracteres.
    """
    if len(order_id) > _MAX_BINANCE_ID_LEN:
        raise ValueError(
            f"CRITICAL: ClientOrderId '{order_id}' exceeds "
            f"{_MAX_BINANCE_ID_LEN} chars limit. Length: {len(order_id)}"
        )


# --- Funciones legacy ---
# Mantenidas para compatibilidad con código existente.


def generate_client_order_id(
    symbol: str, side: str, signal_ts: float, instance_id: str
) -> str:
    """DEPRECADO: Usar generate_order_ids().

    Genera un client_order_id para entrada (formato legacy).
    """
    entry_id, _, _ = generate_order_ids(symbol, side, signal_ts, instance_id)
    return entry_id


def _extract_client_order_id(order: dict) -> str:
    if not isinstance(order, dict):
        return ""
    direct = order.get("clientOrderId")
    if direct:
        return str(direct)
    info = order.get("info") or {}
    if not isinstance(info, dict):
        return ""
    return str(info.get("clientOrderId") or info.get("origClientOrderId") or "")


def _build_open_order_index(open_orders):
    by_client_order_id = {}
    by_symbol = {}
    for order in open_orders or []:
        if not isinstance(order, dict):
            continue
        symbol = normalize_position_symbol(order.get("symbol", ""))
        if symbol:
            by_symbol.setdefault(symbol, []).append(order)
        coid = _extract_client_order_id(order)
        if coid:
            by_client_order_id[coid] = order
    return by_client_order_id, by_symbol


def _bool_reduce_only_order(order: dict) -> bool:
    info = order.get("info") or {}
    raw = order.get("reduceOnly", info.get("reduceOnly", False))
    if isinstance(raw, bool):
        return raw
    return str(raw).lower() in {"true", "1", "yes"}


def _bool_close_position(order: dict) -> bool:
    info = order.get("info") or {}
    raw = order.get("closePosition", info.get("closePosition", False))
    if isinstance(raw, bool):
        return raw
    return str(raw).lower() in {"true", "1", "yes"}


# Bound for a long budget stop that would sit at or below zero (pre-budget 5%).
_NONPOSITIVE_STOP_FALLBACK_FRACTION = 0.05


def classify_adoption_stops(
    open_orders_by_symbol: dict,
    symbol: str,
    side: str,
    expected_stop_price: float,
    price_tick: float = 0.0,
    position_amount: float = 0.0,
    plan: dict | None = None,
) -> tuple:
    """Split existing stops into ``(retained, superseded)`` for an adoption.

    ``retained`` is a verifiable HARD SL whose trigger is no laxer than the
    budget-derived target and whose size covers the whole position. Every other
    structural stop for this side is ``superseded``: it is cancelled only after
    a validated replacement exists, never before (create -> validate -> cancel).

    Retention is decided by the TRIGGER LEVEL, never by the order identity: a
    manually placed exchange stop always carries its own clientOrderId, so an
    identity check would misclassify a stronger external stop. Shared by both
    adoption paths (wallet sync and bootstrap) so they cannot disagree.

    When the budget target is known to be crossed the target cannot be placed,
    so replacing a stop with it would only fail. Then
    the most protective independently verified full-coverage stop is retained
    instead (S3): nothing is moved outward and nothing is cancelled; the caller
    judges that retained stop against the budget and HALTs for manual review.
    """
    expected_side = "SELL" if str(side).upper() == "BUY" else "BUY"
    from core.execution_safety import hard_sl_protective_order, hard_sl_trigger_adequate

    retained = None
    superseded = []
    for order in open_orders_by_symbol.get(symbol, []) or []:
        if not hard_sl_protective_order(order, {"side": side}):
            continue
        if str(order.get("side") or "").upper() != expected_side:
            continue
        # A far-away or unreadable trigger is not coverage for the adopted SL.
        trigger_ok, _ = hard_sl_trigger_adequate(
            order,
            expected_sl_side=expected_side.lower(),
            expected_stop_price=expected_stop_price,
            price_tick=price_tick,
        )
        if (
            trigger_ok
            and retained is None
            and _orphan_stop_covers(order, position_amount)
        ):
            retained = order
            continue
        superseded.append(order)
    if retained is None and plan is not None and plan.get("crossed") is True:
        retained = most_protective_verified_stop(superseded, side, position_amount)
        if retained is not None:
            superseded = []
    return retained, superseded


def most_protective_verified_stop(orders, side: str, position_amount: float):
    """Tightest full-coverage stop whose trigger level is readable, else None."""
    is_buy = str(side).upper() == "BUY"
    best = None
    best_trigger = None
    for order in orders:
        trigger = adoption_stop_trigger(order)
        if trigger is None or not _orphan_stop_covers(order, position_amount):
            continue
        if (
            best is None
            or best_trigger is None
            or (trigger > best_trigger if is_buy else trigger < best_trigger)
        ):
            best, best_trigger = order, trigger
    return best


def adoption_stop_trigger(order) -> float | None:
    """Readable trigger price of an existing stop, else None (never invented)."""
    if not isinstance(order, dict):
        return None
    info = order.get("info")
    sources = (order, info if isinstance(info, dict) else {})
    raw = [
        src.get(field)
        for src in sources
        for field in ("triggerPrice", "stopPrice")
        if src.get(field) is not None
    ]
    values = [_positive_number(value) for value in raw]
    if not values or any(value is None for value in values):
        return None
    triggers = [value for value in values if value is not None]
    return triggers[0] if max(triggers) == min(triggers) else None


def _positive_number(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def reference_price_from_position(position) -> float | None:
    """Mark price already present in a fetched position payload, else None."""
    if not isinstance(position, dict):
        return None
    info = position.get("info")
    info = info if isinstance(info, dict) else {}
    return _positive_number(position.get("markPrice") or info.get("markPrice"))


def _snap_to_tick(price: float, tick: float, *, up: bool) -> float:
    """Nearest attainable grid price at or beyond ``price`` (float-noise tolerant)."""
    if tick <= 0:
        return price
    ratio = price / tick
    nearest = round(ratio)
    if abs(ratio - nearest) <= 1e-9 * max(1.0, abs(ratio)):
        return round(nearest * tick, 12)
    return round((math.ceil(ratio) if up else math.floor(ratio)) * tick, 12)


def _tightest_placeable(reference: float, tick: float, is_buy: bool) -> float:
    """Closest grid trigger strictly on the protective side of the reference."""
    if tick <= 0:
        return reference
    ratio = reference / tick
    nearest = round(ratio)
    if abs(ratio - nearest) <= 1e-9 * max(1.0, abs(ratio)):
        steps = nearest - 1 if is_buy else nearest + 1
    else:
        steps = math.floor(ratio) if is_buy else math.ceil(ratio)
    return round(steps * tick, 12)


def _orphan_stop_covers(order: dict, position_amount: float) -> bool:
    """Whether an existing stop protects the whole adopted position."""
    if _bool_close_position(order):
        return True
    try:
        stop_amount = float(order.get("amount") or 0.0)
        expected = float(position_amount or 0.0)
    except (TypeError, ValueError):
        return False
    return expected > 0 and stop_amount >= expected


def plan_adoption_stop(
    *,
    entry: float,
    amount: float,
    side: str,
    balance: float,
    risk_fraction: float,
    price_tick: float,
    preferred_stop: float | None = None,
    reference_price: float | None = None,
) -> dict | None:
    """Budget-derived protective stop for an externally adopted REAL position.

    Shared by wallet sync and bootstrap reconciliation so both adoption paths
    bound the nominal risk with ``combined_risk_budget_usd`` instead of a
    literal +/-5% or an unbounded ATR distance.

    Returns ``None`` when the inputs cannot be bounded (missing/non-finite
    entry, size, balance or risk fraction): the caller then keeps the existing
    emergency fail-safe. Otherwise ``target_stop`` is always positive, on the
    tick grid and inside the budget (directional loss, so a stop beyond the
    entry on the profit side costs nothing), never looser than ``preferred_stop``
    when that one is more protective and placeable.

    ``reference_price`` is the current trigger-reference price the caller
    already holds. With it, a target on the wrong side of the market (a sell
    stop at/above, or a buy stop at/below, the price) is ``crossed``: it cannot
    be placed, so it is never "within budget" (``over_budget``) and
    ``achievable_stop`` is the tightest grid trigger the market still allows.
    Without it ``crossed`` is ``None`` (unknown, never assumed False) and the
    legacy loss-side floor of one tick from entry applies. ``over_budget``
    means protection can be kept but the position cannot be made compliant
    (manual resolution required); callers judge a retained stop on its own
    trigger via ``adoption_over_budget``.
    """
    numbers = {}
    for name, raw in (
        ("entry", entry),
        ("amount", amount),
        ("balance", balance),
        ("risk_fraction", risk_fraction),
        ("price_tick", price_tick),
    ):
        if raw is None or isinstance(raw, bool):
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(value):
            return None
        numbers[name] = value
    side_key = str(side or "").upper()
    if side_key not in {"BUY", "SELL"}:
        return None
    if numbers["entry"] <= 0 or numbers["amount"] <= 0:
        return None
    if numbers["balance"] <= 0 or numbers["risk_fraction"] <= 0:
        return None
    if numbers["price_tick"] < 0:
        return None
    # Local import keeps this module's import graph unchanged.
    from core.risk_engine import combined_risk_budget_usd

    budget_usd = float(
        combined_risk_budget_usd(numbers["balance"], numbers["risk_fraction"])
    )
    if not math.isfinite(budget_usd) or budget_usd <= 0:
        return None
    entry_price = numbers["entry"]
    tick = numbers["price_tick"]
    is_buy = side_key == "BUY"
    direction = -1.0 if is_buy else 1.0
    budget_distance = budget_usd / numbers["amount"]
    # A long budget stop at or below zero is no stop at all: bound it to the
    # pre-budget 5% stop (the budget cannot bind such a position anyway).
    budget_level = entry_price + direction * budget_distance
    if budget_level <= 0:
        budget_level = entry_price * (1.0 - _NONPOSITIVE_STOP_FALLBACK_FRACTION)
    level = _snap_to_tick(budget_level, tick, up=is_buy)
    reference = _positive_number(reference_price)

    def _beyond_reference(price: float) -> bool:
        return reference is not None and (
            price >= reference if is_buy else price <= reference
        )

    def _tighter(candidate: float, other: float) -> bool:
        return candidate > other if is_buy else candidate < other

    crossed: bool | None = None
    # A zero tick means unknown metadata: no loss-side floor and no snapping.
    floor_level = entry_price + direction * tick if tick > 0 else None
    if reference is not None:
        crossed = _beyond_reference(level)
        over_budget = crossed
        achievable = _tightest_placeable(reference, tick, is_buy)
    else:
        over_budget = tick > 0 and budget_distance < tick * (1.0 - 1e-9)
        achievable = floor_level if floor_level is not None else level
        if floor_level is not None:
            level = min(level, floor_level) if is_buy else max(level, floor_level)
    preferred = _positive_number(preferred_stop)
    if preferred is not None and not crossed:
        on_loss_side = preferred < entry_price if is_buy else preferred > entry_price
        candidate = _snap_to_tick(preferred, tick, up=is_buy)
        if floor_level is not None and reference is None:
            candidate = (
                min(candidate, floor_level) if is_buy else max(candidate, floor_level)
            )
        if (
            on_loss_side
            and _tighter(candidate, level)
            and not _beyond_reference(candidate)
        ):
            level = candidate
    loss_usd = numbers["amount"] * (
        (entry_price - level) if is_buy else (level - entry_price)
    )
    return {
        "budget_usd": budget_usd,
        "budget_distance": budget_distance,
        "required_stop": budget_level,
        "achievable_stop": achievable,
        "target_stop": level,
        # Rounded: the grid subtraction carries ~1e-12 float noise.
        "nominal_risk_usd": round(max(loss_usd, 0.0), 9),
        "over_budget": bool(over_budget),
        "crossed": crossed,
        "reference_price": reference,
    }


def adoption_over_budget(
    plan: dict | None, retained, *, side: str, entry: float, amount: float
) -> bool:
    """Whether the adoption must HALT as over budget, judged on real protection.

    A retained stop is assessed on its OWN trigger with the directional nominal
    loss (a profitable trailing stop costs nothing, never ``abs``); an unreadable
    trigger cannot claim compliance. Without a retained stop the plan's verdict
    (crossed or unattainable target) applies to the stop about to be placed.
    """
    if plan is None:
        return False
    if retained is None:
        return bool(plan.get("over_budget"))
    trigger = adoption_stop_trigger(retained)
    if trigger is None:
        return True
    distance = (
        float(entry) - trigger if str(side).upper() == "BUY" else trigger - float(entry)
    )
    return float(amount) * distance > plan["budget_usd"] * (1.0 + 1e-9)


def adoption_risk_budget_details(
    plan: dict,
    *,
    symbol: str,
    side: str,
    entry: float,
    amount: float,
    protection_verified: bool,
    source: str,
    retained_trigger: float | None = None,
) -> dict:
    """Structured details for the distinct over-budget adoption event."""
    nominal_risk = plan["nominal_risk_usd"]
    # Which stop the figure describes: the retained one, or the planned target
    # (which may be unplaceable when no stop could be retained).
    basis = "planned_target"
    if retained_trigger is not None:
        basis = "retained_stop"
        # The retained stop is the real protection: report ITS directional risk.
        distance = (
            float(entry) - retained_trigger
            if str(side).upper() == "BUY"
            else retained_trigger - float(entry)
        )
        nominal_risk = max(float(amount) * distance, 0.0)
    return {
        "symbol": str(symbol),
        "side": str(side or "").upper(),
        "entry": float(entry),
        "amount": float(amount),
        "required_stop": plan["required_stop"],
        "achievable_stop": plan["achievable_stop"],
        "budget_usd": plan["budget_usd"],
        "nominal_risk_usd": nominal_risk,
        "protection_verified": bool(protection_verified),
        "crossed": plan.get("crossed"),
        "reference_price": plan.get("reference_price"),
        "retained_trigger": retained_trigger,
        "nominal_risk_basis": basis,
        "source": str(source),
    }


def halt_adoption_risk_budget(
    bot, symbol: str, details: dict, append_event_fn=None
) -> None:
    """Keep verified protection, block new entries and require manual review.

    Selected user policy for externally opened exposure that cannot meet its
    entry-based budget (odd/tasks/real-stop-risk-hardening.md, S3/L2):
    Conservar proteccion + HALT y resolucion manual.
    """
    bot.is_paused = True
    bot.integrity_lock_active = True
    setattr(bot, "halt_system_active", True)
    payload = dict(details or {})
    with bot.db_lock:
        bot.brain.save_error_snapshot(
            str(symbol), "ADOPTION_RISK_BUDGET_EXCEEDED", payload
        )
    # Resolved at call time so callers can pass their own module's sink.
    emit_event = append_event_fn or append_execution_event
    emit_event(bot, "ADOPTION_RISK_BUDGET_EXCEEDED", payload)
    bot.log(
        f"🛑 ADOPTION_RISK_BUDGET_EXCEEDED {symbol}: stop requerido "
        f"{payload.get('required_stop')} / alcanzable {payload.get('achievable_stop')} "
        f"> presupuesto ${payload.get('budget_usd')}. "
        "Protección conservada; HALT hasta resolución manual."
    )


def cancel_superseded_adoption_stops(
    bot, symbol: str, superseded_stops, replacement_id
) -> None:
    """Cancel superseded adoption stops only AFTER a validated replacement.

    A failed cancel leaves an extra reduce-only stop, which cannot add
    exposure; it is reported for manual cleanup instead of halting.
    """
    cancel = getattr(bot.execution, "cancel_order", None)
    if not callable(cancel):
        return
    for order in superseded_stops or []:
        stale_id = str((order or {}).get("id") or "")
        if not stale_id or stale_id == str(replacement_id or ""):
            continue
        try:
            cancel(symbol, stale_id)
        except Exception as cancel_error:
            bot.log(
                f"⚠️ No se pudo cancelar stop previo {stale_id} de {symbol}: {cancel_error}"
            )
            append_execution_event(
                bot,
                "ORPHAN_SUPERSEDED_STOP_CANCEL_FAILED",
                {
                    "symbol": symbol,
                    "stale_sl_id": stale_id,
                    "error": str(cancel_error)[:180],
                },
            )


def _adoption_risk_balance(bot) -> float:
    """Balance used for the adoption budget: exchange first, local fallback."""
    read_balance = getattr(bot, "get_current_balance", None)
    if callable(read_balance):
        try:
            balance = float(read_balance() or 0.0)
        except Exception as error:
            bot.log(
                f"⚠️ Adopción sin balance verificable para el presupuesto de riesgo: {error}"
            )
            balance = 0.0
        if math.isfinite(balance) and balance > 0:
            return balance
    try:
        local_balance = float(getattr(bot, "balance", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return local_balance if math.isfinite(local_balance) and local_balance > 0 else 0.0


def _normalize_order_status(raw_status: str) -> str:
    status = str(raw_status or "").upper()
    if status in {"NEW", "OPEN", "PARTIALLY_FILLED"}:
        return "OPEN"
    if status in {"FILLED", "CLOSED"}:
        return "FILLED"
    if status in {"CANCELED", "CANCELLED", "REJECTED", "EXPIRED"}:
        return "CANCELED"
    return status or "UNKNOWN"


def generate_child_client_order_id(entry_client_order_id: str, leg: str) -> str:
    """Genera ID corto y determinista para legs (SL/TP) de recovery.

    Formato: {leg_prefix}_{hash}
    - Máximo _MAX_SAFE_ID_LEN (32) caracteres
    - Valida contra _MAX_BINANCE_ID_LEN (36)
    """
    leg_safe = str(leg or "LEG").upper()[:6]
    # Hash de la semilla; no concatenar entry_client_order_id completo para evitar exceder limite
    raw = f"{entry_client_order_id}|{leg_safe}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    result = f"{leg_safe}_{digest}"[:_MAX_SAFE_ID_LEN]

    # Validacion estructural
    if len(result) > _MAX_SAFE_ID_LEN:
        raise ValueError(
            f"CRITICAL: child ID '{result}' exceeds {_MAX_SAFE_ID_LEN} chars limit. "
            f"Length: {len(result)}"
        )
    if len(result) > _MAX_BINANCE_ID_LEN:
        raise ValueError(
            f"CRITICAL: child ID '{result}' exceeds Binance 36 chars limit. Length: {len(result)}"
        )
    return result


def _validate_orphan_size(entry: float, amount: float) -> tuple:
    """Valida el tamaño de una posición huérfana.
    Returns: (is_valid: bool, reason: str, size_usd: float)
    """
    min_size = float(getattr(OperationalConfig, "ORPHAN_ADOPTION_MIN_SIZE_USD", 10.0))
    max_size = float(
        getattr(OperationalConfig, "ORPHAN_ADOPTION_MAX_SIZE_USD", 10000.0)
    )
    size_usd = entry * amount

    if size_usd < min_size:
        return False, f"tamaño ${size_usd:.2f} < mínimo ${min_size:.2f}", size_usd
    if size_usd > max_size:
        return False, f"tamaño ${size_usd:.2f} > máximo ${max_size:.2f}", size_usd
    return True, "", size_usd


def _compute_orphan_sl(entry: float, side: str, market_price: float) -> float:
    """Calcula SL dinámico para posición huérfana."""
    if market_price and market_price > 0:
        atr_multiplier = float(
            getattr(OperationalConfig, "ORPHAN_SL_ATR_MULTIPLIER", 2.0)
        )
        if side == "BUY":
            return entry - (market_price * atr_multiplier / 100.0)
        else:
            return entry + (market_price * atr_multiplier / 100.0)

    percentage = float(getattr(OperationalConfig, "ORPHAN_SL_PERCENTAGE", 0.005))
    if side == "BUY":
        return entry * (1 - percentage)
    else:
        return entry * (1 + percentage)


def _verify_orphan_multiple(bot, symbol: str) -> tuple:
    """Verifica huérfano desde múltiples endpoints.
    Returns: (is_valid: bool, reason: str)
    """
    fetch_position = getattr(bot.execution, "fetch_position", None)
    if not callable(fetch_position):
        return True, ""

    try:
        pos = fetch_position(symbol)
        if pos and isinstance(pos, dict):
            amount = float(pos.get("contracts") or 0)
            if abs(amount) > 0:
                return True, ""
            return False, f"fetch_position({symbol}) returned amount=0"
    except Exception as e:
        return False, f"fetch_position failed: {e}"

    return True, ""


def _halt_unadoptable_real_orphan(
    bot, symbol: str, reason: str, details: dict | None = None
):
    bot.is_paused = True
    bot.integrity_lock_active = True
    setattr(bot, "halt_system_active", True)
    payload = dict(details or {})
    payload["reason"] = reason
    with bot.db_lock:
        bot.brain.save_error_snapshot(symbol, "REAL_ORPHAN_UNADOPTABLE_HALT", payload)
    append_execution_event(
        bot,
        "REAL_ORPHAN_UNADOPTABLE_HALT",
        {"symbol": symbol, "reason": reason, **payload},
    )
    bot.log(f"🛑 REAL_ORPHAN_UNADOPTABLE {symbol}: {reason}")


def reconcile_bootstrap_state(bot):
    """Sincroniza estado DB <-> Exchange al arrancar para evitar huérfanos/ghosts."""
    if Config.PAPER_MODE:
        non_simulated = [
            str(state.get("symbol") or trade_key)
            for trade_key, state in (getattr(bot, "active_trades", {}) or {}).items()
            if isinstance(state, dict)
            and not state.get("is_shadow", False)
            and state.get("simulated_real") is False
        ]
        if non_simulated:
            bot.is_paused = True
            bot.integrity_lock_active = True
            bot.halt_system_active = True
            reason = "PERSISTED_REAL_STATE_IN_PAPER"
            details = {"symbols": non_simulated}
            with bot.db_lock:
                bot.brain.save_error_snapshot("SYSTEM", reason, details)
            append_execution_event(bot, f"{reason}_HALT", details)
            bot.log(
                "🛑 Estado REAL persistido detectado al arrancar PAPER; "
                "se requiere reconciliación REAL explícita."
            )
            return
    if Config.PAPER_MODE and not getattr(
        bot.execution, "supports_real_positions", True
    ):
        if not bool(getattr(bot, "_simulated_wallet_initialized", False)) and not float(
            getattr(bot, "balance", 0.0) or 0.0
        ):
            with bot.balance_lock:
                bot.balance = Config.PAPER_INITIAL_BALANCE
        restore_simulated_available_balance(bot)
        if not float(getattr(bot, "daily_initial_balance", 0.0) or 0.0):
            bot.daily_initial_balance = Config.PAPER_INITIAL_BALANCE
        if not bool(getattr(bot, "halt_system_active", False)):
            bot.integrity_lock_active = False
        return
    try:
        with bot.lock:
            db_snapshot = dict(bot.active_trades)

        try:
            positions = bot.execution.fetch_positions() or []
        except Exception as error:
            bot.log(
                f"⚠️ Reconciliación abortada: no se pudieron consultar posiciones del exchange: {error}"
            )
            if not Config.PAPER_MODE:
                bot.is_paused = True
                bot.integrity_lock_active = True
                setattr(bot, "halt_system_active", True)
                with bot.db_lock:
                    bot.brain.save_error_snapshot(
                        "SYSTEM",
                        "BOOTSTRAP_RECONCILIATION_FAILED",
                        {"error": str(error)[:220], "source": "fetch_positions"},
                    )
                append_execution_event(
                    bot,
                    "BOOTSTRAP_RECONCILIATION_FAILED_HALT",
                    {"error": str(error)[:180]},
                )
            return
        open_orders = []
        fetch_open_orders = getattr(bot.execution, "fetch_open_orders", None)
        if callable(fetch_open_orders):
            try:
                open_orders = fetch_open_orders() or []
            except Exception as error:
                bot.log(
                    f"⚠️ No se pudieron consultar open orders en reconciliación: {error}"
                )
                if not Config.PAPER_MODE:
                    bot.is_paused = True
                    bot.integrity_lock_active = True
                    setattr(bot, "halt_system_active", True)
                    with bot.db_lock:
                        bot.brain.save_error_snapshot(
                            "SYSTEM",
                            "BOOTSTRAP_RECONCILIATION_FAILED",
                            {"error": str(error)[:220], "source": "fetch_open_orders"},
                        )
                    append_execution_event(
                        bot,
                        "BOOTSTRAP_RECONCILIATION_FAILED_HALT",
                        {"error": str(error)[:180], "source": "fetch_open_orders"},
                    )
                    return
        raw_positions = []
        sides_by_symbol = {}
        for pos in positions:
            amount = float(pos.get("contracts") or 0)
            if abs(amount) <= 0:
                continue
            symbol = normalize_position_symbol(pos.get("symbol", ""))
            if not symbol:
                continue
            side = "BUY"
            if pos.get("side") == "short":
                side = "SELL"
            elif pos.get("side") not in ("long", "short"):
                raw_amt = float(pos.get("info", {}).get("positionAmt", 0) or 0)
                side = "BUY" if raw_amt > 0 else "SELL"
            side = normalize_trade_side(side)
            raw_positions.append(
                {
                    "symbol": symbol,
                    "side": side,
                    "entry": float(pos.get("entryPrice") or 0),
                    "amount": abs(amount),
                    "mark": reference_price_from_position(pos),
                }
            )
            sides_by_symbol.setdefault(symbol, set()).add(side)

        db_snapshot = {}
        for key, state in dict(bot.active_trades).items():
            if not isinstance(state, dict):
                db_snapshot[key] = state
                continue
            state.setdefault("trade_key", str(key))
            db_snapshot[str(key)] = state

        exchange_positions = {}
        for pos in raw_positions:
            symbol = pos["symbol"]
            side = pos["side"]
            side_key = make_trade_key(symbol, side, force_side=True)
            force_side_key = (
                len(sides_by_symbol.get(symbol, set())) > 1 or side_key in db_snapshot
            )
            trade_key = make_trade_key(symbol, side, force_side=force_side_key)
            exchange_positions[trade_key] = {
                "symbol": symbol,
                "side": side,
                "entry": pos["entry"],
                "amount": pos["amount"],
                "mark": pos["mark"],
                "trade_key": trade_key,
            }

        open_orders_by_coid, open_orders_by_symbol = _build_open_order_index(
            open_orders
        )

        db_keys = {
            s for s, t in db_snapshot.items() if not (t or {}).get("is_shadow", False)
        }
        position_keys = set(exchange_positions.keys())

        adopted = 0
        lost = 0
        pending_open = 0
        intent_expired = 0

        # Caso 1: posición en Exchange pero no en DB -> adopción forzosa
        missing_in_db = sorted(position_keys - db_keys)
        # Budget for adopted exposure (S2): read once, before any orphan is
        # protected, so every adoption uses the same combined risk budget.
        adoption_balance = _adoption_risk_balance(bot) if missing_in_db else 0.0
        for trade_key in missing_in_db:
            info = exchange_positions[trade_key]
            symbol = info["symbol"]
            entry_price = info["entry"]
            amount = info["amount"]

            size_valid, size_reason, size_usd = _validate_orphan_size(
                entry_price, amount
            )
            if not size_valid:
                bot.log(f"⚠️ Huérfano {symbol} rechazado: {size_reason}")
                if not Config.PAPER_MODE:
                    _halt_unadoptable_real_orphan(
                        bot,
                        symbol,
                        size_reason,
                        {"entry": entry_price, "amount": amount},
                    )
                continue

            verify_valid, verify_reason = _verify_orphan_multiple(bot, symbol)
            if not verify_valid:
                bot.log(
                    f"⚠️ Huérfano {symbol} rechazado: verificación múltiple falló: {verify_reason}"
                )
                if not Config.PAPER_MODE:
                    _halt_unadoptable_real_orphan(
                        bot,
                        symbol,
                        verify_reason,
                        {"entry": entry_price, "amount": amount, "size_usd": size_usd},
                    )
                continue

            market_price = 0.0
            fetch_ticker = getattr(bot.execution, "fetch_ticker", None)
            if callable(fetch_ticker):
                try:
                    ticker = fetch_ticker(symbol)
                    market_price = float(
                        ticker.get("last") or ticker.get("markPrice") or 0.0
                    )
                except Exception as e:
                    bot.log(f"⚠️ No se pudo obtener ticker para {symbol}: {e}")

            # S2: the adopted stop is derived from the combined risk budget, not
            # from a literal percentage. `_compute_orphan_sl` stays as the
            # preferred (tighter) candidate; the budget caps the risk.
            price_tick = price_tick_for_symbol(
                getattr(bot.execution, "exchange", None), symbol
            )
            legacy_sl = _compute_orphan_sl(entry_price, info["side"], market_price)
            risk_plan = plan_adoption_stop(
                entry=entry_price,
                amount=amount,
                side=info["side"],
                balance=adoption_balance,
                risk_fraction=getattr(Config, "RISK_PER_TRADE_PCT", 0.0),
                price_tick=price_tick,
                preferred_stop=legacy_sl,
                # The ticker is the trigger-reference price (STOP_MARKET uses the
                # last price); the position's mark price is only the fallback.
                reference_price=market_price if market_price > 0 else info.get("mark"),
            )
            # Unbounded inputs keep the legacy fail-safe stop (S3).
            sl = risk_plan["target_stop"] if risk_plan is not None else legacy_sl
            adopted_trade = {
                "trade_key": trade_key,
                "symbol": symbol,
                "side": info["side"],
                "entry": entry_price,
                "amount": amount,
                "size_usd": size_usd,
                "open_time": utc_now_iso(),
                "pnl": 0.0,
                "is_shadow": False,
                "simulated_real": False,
                "sector": "OTHE",
                "sl": sl,
                "tp": 0.0,
                "trailing_active": False,
                "early_be_armed": False,
                "mae_price": entry_price,
                "mfe_price": entry_price,
                "market_snapshot": {
                    "is_adopted": True,
                    "prob_final": 99.0,
                    "market_price": market_price,
                },
                "adopted_orphan": True,
            }
            entry_coid, sl_coid, _tp_coid = generate_order_ids(
                symbol,
                info["side"],
                utc_now().timestamp(),
                str(getattr(bot, "instance_uuid", "bootstrap-reconcile")),
            )
            adopted_trade["entry_client_order_id"] = entry_coid
            adopted_trade["sl_client_order_id"] = sl_coid
            retained_stop, superseded_stops = classify_adoption_stops(
                open_orders_by_symbol,
                symbol,
                info["side"],
                sl,
                price_tick,
                float(amount),
                plan=risk_plan,
            )
            # Over budget is judged on the stop that actually protects (S3).
            over_budget = adoption_over_budget(
                risk_plan,
                retained_stop,
                side=info["side"],
                entry=entry_price,
                amount=amount,
            )
            if over_budget:
                adopted_trade["adoption_risk_budget_exceeded"] = True

            def _retain_existing_stop(stop, adopted_trade=adopted_trade):
                """Record an existing verified stop as THE protection (S3).

                Returns False when another record already occupies the key: that
                conflict is recorded visibly and only this adoption is skipped
                (R1-bootstrap-conflict-skip, R2-002).
                """
                stop_over = adoption_over_budget(
                    risk_plan,
                    stop,
                    side=info["side"],
                    entry=entry_price,
                    amount=amount,
                )
                adopted_trade["sl_exchange_order_id"] = stop.get("id")
                level = adoption_stop_trigger(stop)
                if level is not None:
                    # Record the real protection, never a target that is not
                    # on the exchange: wallet section A and the guardian both
                    # compare `sl` against the stop that actually exists.
                    adopted_trade["sl"] = level
                adopted_trade["sl_client_order_id"] = (
                    _extract_client_order_id(stop)
                    or adopted_trade["sl_client_order_id"]
                )
                adopted_trade["status"] = "OPEN"
                if stop_over:
                    # The final judgment is on the retained stop: the saved
                    # record carries the per-trade over-budget marker, not
                    # only the plan verdict (R4-retained-halt-flag).
                    adopted_trade["adoption_risk_budget_exceeded"] = True
                # One bot.lock acquisition with bot.db_lock nested (ascending
                # order, T5a discipline), checked before the write: the record
                # and its persisted row appear together, and a concurrent
                # writer is never overwritten.
                conflict = None
                with bot.lock:
                    existing = bot.active_trades.get(trade_key)
                    if existing is not None and existing is not adopted_trade:
                        conflict = {
                            "symbol": symbol,
                            "trade_key": trade_key,
                            "existing_status": str(
                                (existing or {}).get("status") or ""
                            ),
                            "retained_stop_id": str(stop.get("id") or ""),
                            # Marks this conflict as the reason the record was
                            # skipped, so an over-budget halt on the same pass
                            # is attributable to the contended key.
                            "key_conflict": True,
                        }
                    else:
                        bot.active_trades[trade_key] = adopted_trade
                        with bot.db_lock:
                            bot.brain.save_active_trade_state(trade_key, adopted_trade)
                if conflict is not None:
                    # Skip only the occupied record, visibly: the existing record
                    # already tracks that exposure, so the pass continues and
                    # nothing is silently counted as adopted (R1/R2-002).
                    with bot.db_lock:
                        bot.brain.save_error_snapshot(
                            symbol, "BOOTSTRAP_ADOPTION_KEY_CONFLICT", conflict
                        )
                    append_execution_event(
                        bot, "BOOTSTRAP_ADOPTION_KEY_CONFLICT", conflict
                    )
                    bot.log(
                        f"↩️ {symbol}: otro registro ya ocupa {trade_key}; "
                        "se omite solo esta adopción (conflicto visible)."
                    )
                    if stop_over:
                        # The conflict skips the record, never the budget
                        # enforcement: a retained stop over budget still
                        # HALTs for manual resolution exactly like the
                        # non-conflict path, attributable via the recorded
                        # key_conflict marker
                        # (R1-bootstrap-conflict-overbudget-halt-skip).
                        halt_adoption_risk_budget(
                            bot,
                            symbol,
                            adoption_risk_budget_details(
                                risk_plan,
                                symbol=symbol,
                                side=info["side"],
                                entry=entry_price,
                                amount=amount,
                                protection_verified=True,
                                source="bootstrap_reconciliation",
                                retained_trigger=adoption_stop_trigger(stop),
                            ),
                        )
                    return False
                if stop_over:
                    halt_adoption_risk_budget(
                        bot,
                        symbol,
                        adoption_risk_budget_details(
                            risk_plan,
                            symbol=symbol,
                            side=info["side"],
                            entry=entry_price,
                            amount=amount,
                            protection_verified=True,
                            source="bootstrap_reconciliation",
                            retained_trigger=adoption_stop_trigger(stop),
                        ),
                    )
                return True

            if retained_stop:
                # Existing verifiable protection is at least as protective as the
                # budget target: retain it instead of replacing it.
                if _retain_existing_stop(retained_stop):
                    adopted += 1
                continue
            # A rejected or unverified replacement must never discard an
            # independently verified full-coverage stop that is still in the book.
            fallback_stop = (
                most_protective_verified_stop(
                    superseded_stops, info["side"], float(amount)
                )
                if risk_plan is not None
                else None
            )
            keep_fallback = False
            if superseded_stops:
                bot.log(
                    f"🔧 HARD_SL_REPLACE {symbol}: "
                    f"{len(superseded_stops)} stop(s) previos no cubren el objetivo de "
                    "presupuesto; se reemplazan en orden crear-validar-cancelar."
                )
            try:
                orphan_side = str(info["side"])
                orphan_position_side = (
                    ("LONG" if orphan_side.upper() == "BUY" else "SHORT")
                    if bool(getattr(bot, "is_hedge_mode", False))
                    else None
                )
                sl_order = bot.execution.place_hard_sl(
                    symbol,
                    orphan_side,
                    amount,
                    sl,
                    client_order_id=sl_coid,
                    params={"positionSide": orphan_position_side}
                    if orphan_position_side
                    else None,
                )
                sl_ack_ok, sl_ack_reason = hard_sl_ack_looks_valid(
                    sl_order,
                    expected_symbol=symbol,
                    expected_sl_side=sl_side_for_trade_side(orphan_side),
                    expected_amount=amount,
                    expected_stop_price=sl,
                    price_tick=price_tick,
                )
                if sl_order and sl_ack_ok:
                    adopted_trade["sl_exchange_order_id"] = sl_order.get("id")
                    adopted_trade["status"] = "OPEN"
                    with bot.lock:
                        bot.active_trades[trade_key] = adopted_trade
                    with bot.db_lock:
                        bot.brain.save_active_trade_state(trade_key, adopted_trade)
                    # The replacement is validated: only now cancel the weaker
                    # stops it supersedes (create -> validate -> cancel).
                    cancel_superseded_adoption_stops(
                        bot, symbol, superseded_stops, sl_order.get("id")
                    )
                elif fallback_stop is not None:
                    keep_fallback = True
                    bot.log(
                        f"⚠️ Reemplazo de SL rechazado para {symbol} "
                        f"({(sl_ack_reason or 'sin ACK')[:120]}); se conserva el stop "
                        "verificado existente."
                    )
                else:
                    bot.is_paused = True
                    bot.integrity_lock_active = True
                    setattr(bot, "halt_system_active", True)
                    adopted_trade["status"] = "ADOPTED_UNPROTECTED"
                    with bot.lock:
                        bot.active_trades[trade_key] = adopted_trade
                    with bot.db_lock:
                        bot.brain.save_active_trade_state(trade_key, adopted_trade)
                        bot.brain.save_error_snapshot(
                            symbol,
                            "ORPHAN_HARD_SL_ATTACH_FAILED",
                            {
                                "sl": sl,
                                "amount": amount,
                                "side": info["side"],
                                "ack_reason": sl_ack_reason[:160]
                                if sl_ack_reason
                                else "",
                            },
                        )
                    append_execution_event(
                        bot,
                        "ORPHAN_HARD_SL_ATTACH_FAILED_HALT",
                        {
                            "symbol": symbol,
                            "sl": sl,
                            "amount": amount,
                            "ack_reason": sl_ack_reason[:120] if sl_ack_reason else "",
                        },
                    )
            except Exception as e:
                bot.log(f"⚠️ No se pudo adjuntar SL para huérfana {symbol}: {e}")
                # An exception is NOT an explicit rejection: the placement
                # outcome is UNKNOWN (a timeout may have been accepted), so it
                # fails closed even when a verified fallback stop exists.
                # An invalid ACK keeps the fallback above; never this branch.
                bot.is_paused = True
                bot.integrity_lock_active = True
                setattr(bot, "halt_system_active", True)
                adopted_trade["status"] = "ADOPTED_UNPROTECTED"
                with bot.lock:
                    bot.active_trades[trade_key] = adopted_trade
                with bot.db_lock:
                    bot.brain.save_active_trade_state(trade_key, adopted_trade)
                    bot.brain.save_error_snapshot(
                        symbol,
                        "ORPHAN_HARD_SL_ATTACH_EXCEPTION",
                        {
                            "error": str(e)[:220],
                            "sl": sl,
                            "amount": amount,
                            "sl_client_order_id": sl_coid,
                        },
                    )

            if keep_fallback and fallback_stop is not None:
                if _retain_existing_stop(fallback_stop):
                    adopted += 1
                continue
            if over_budget:
                halt_adoption_risk_budget(
                    bot,
                    symbol,
                    adoption_risk_budget_details(
                        risk_plan,
                        symbol=symbol,
                        side=info["side"],
                        entry=entry_price,
                        amount=amount,
                        protection_verified=bool(
                            adopted_trade.get("sl_exchange_order_id")
                        ),
                        source="bootstrap_reconciliation",
                    ),
                )
            send_telegram_msg(
                f"🚨 *POSICIÓN HUÉRFANA ADOPTADA*\n"
                f"Símbolo: {symbol}\n"
                f"Lado: {info['side']}\n"
                f"Entry: {entry_price:.6f}\n"
                f"Market: {market_price:.6f}\n"
                f"Size: ${size_usd:.2f}\n"
                f"SL: {sl:.6f}"
            )
            adopted += 1

        # Caso 2: en DB abierta pero no en Exchange -> LOST_IN_TRANSMISSION
        safe_pending_keys = set()
        expired_keys = set()
        for trade_key in sorted(db_keys - position_keys):
            state = db_snapshot.get(trade_key) or {}
            if not isinstance(state, dict):
                continue
            state.setdefault("trade_key", trade_key)
            symbol = normalize_position_symbol(state.get("symbol", trade_key))
            entry_coid = str(state.get("entry_client_order_id") or "")
            if not entry_coid:
                continue

            status = str(state.get("status") or "").upper()

            intent_created = state.get("intent_created_at_utc") or state.get(
                "open_time"
            )
            intent_age_seconds = None
            if intent_created:
                try:
                    intent_age_seconds = max(
                        0.0,
                        (
                            utc_now() - parse_datetime_utc(intent_created)
                        ).total_seconds(),
                    )
                except Exception:
                    import traceback as _tb

                    _tb.print_exc()
                    intent_age_seconds = None

            exchange_order = None
            order_lookup_failed = False
            order_lookup_error = ""
            fetch_by_coid = getattr(bot.execution, "fetch_order_by_client_id", None)
            if callable(fetch_by_coid):
                try:
                    exchange_order = fetch_by_coid(symbol, entry_coid)
                except Exception as error:
                    order_lookup_failed = True
                    order_lookup_error = str(error)[:220]
                    bot.log(
                        f"⚠️ Consulta order-by-client-id falló {symbol}/{entry_coid}: {error}"
                    )

            if exchange_order is None and entry_coid in open_orders_by_coid:
                exchange_order = open_orders_by_coid[entry_coid]

            state["intent_last_check_at_utc"] = utc_now_iso()
            state["intent_check_attempts"] = (
                int(state.get("intent_check_attempts", 0) or 0) + 1
            )

            if order_lookup_failed and exchange_order is None:
                state["status"] = "ORDER_LOOKUP_FAILED"
                state["order_lookup_error"] = order_lookup_error
                state["reconciled_at"] = utc_now_iso()
                safe_pending_keys.add(trade_key)
                with bot.lock:
                    bot.active_trades[trade_key] = state
                with bot.db_lock:
                    bot.brain.save_active_trade_state(trade_key, state)
                    bot.brain.save_error_snapshot(
                        symbol,
                        "ORDER_LOOKUP_FAILED",
                        {
                            "entry_client_order_id": entry_coid,
                            "error": order_lookup_error,
                            "reconciliation_ts": state["reconciled_at"],
                        },
                    )
                append_execution_event(
                    bot,
                    "ORDER_LOOKUP_FAILED_KEEP_INTENT",
                    {
                        "symbol": symbol,
                        "entry_client_order_id": entry_coid,
                        "error": order_lookup_error,
                    },
                )
                if not Config.PAPER_MODE:
                    with bot.lock:
                        bot.integrity_lock_active = True
                        setattr(bot, "halt_system_active", True)
                    bot.log(
                        f"🛑 ORDER_LOOKUP_FAILED en {symbol} activa HALT para modo REAL. "
                        f"Requiere intervención manual."
                    )
                    send_telegram_msg(
                        f"🛑 *ORDER_LOOKUP_FAILED* {symbol} activó HALT en modo REAL. "
                        f"Error: {order_lookup_error[:100]}. Requiere intervención manual."
                    )
                continue

            if exchange_order is None:
                if status in {
                    TradeStatus.PENDING_SEND.value,
                    TradeStatus.ENTRY_ACK_UNKNOWN.value,
                }:
                    stale_limit = float(
                        getattr(
                            bot,
                            "pending_send_stale_seconds",
                            PENDING_SEND_STALE_SECONDS,
                        )
                    )
                    age = intent_age_seconds if intent_age_seconds is not None else 0.0

                    if age < stale_limit:
                        state.setdefault("intent_created_at_utc", utc_now_iso())
                        safe_pending_keys.add(trade_key)
                        with bot.lock:
                            bot.active_trades[trade_key] = state
                        with bot.db_lock:
                            bot.brain.save_active_trade_state(trade_key, state)
                        continue

                    with bot.db_lock:
                        bot.brain.save_error_snapshot(
                            symbol,
                            "INTENT_EXPIRED",
                            {
                                "entry_client_order_id": entry_coid,
                                "age_seconds": round(float(age), 3),
                                "stale_limit_seconds": stale_limit,
                                "reconciliation_ts": utc_now_iso(),
                            },
                        )
                        bot.brain.delete_active_trade_state(trade_key)
                    append_execution_event(
                        bot,
                        "INTENT_EXPIRED",
                        {
                            "symbol": symbol,
                            "entry_client_order_id": entry_coid,
                            "age_seconds": round(float(age), 3),
                            "stale_limit_seconds": stale_limit,
                        },
                    )
                    with bot.lock:
                        bot.active_trades.pop(trade_key, None)
                    send_telegram_msg(
                        f"⚠️ *INTENT_EXPIRED* {symbol}\n"
                        f"PENDING_SEND sin orden exchange tras {age:.1f}s. "
                        "Intención descartada por reconciliación."
                    )
                    intent_expired += 1
                    expired_keys.add(trade_key)
                continue
            if not isinstance(exchange_order, dict):
                continue

            status_raw = str(exchange_order.get("status") or "")
            normalized_status = _normalize_order_status(status_raw)
            if normalized_status == "OPEN":
                state["status"] = TradeStatus.PENDING_EXCHANGE_OPEN.value
                state["exchange_open_order_id"] = exchange_order.get("id")
                state["exchange_open_order_status"] = exchange_order.get("status")
                state["reconciled_at"] = utc_now_iso()
                state["intent_created_at_utc"] = (
                    state.get("intent_created_at_utc") or utc_now_iso()
                )
                with bot.lock:
                    bot.active_trades[trade_key] = state
                with bot.db_lock:
                    bot.brain.save_active_trade_state(trade_key, state)
                safe_pending_keys.add(trade_key)
                pending_open += 1
            elif normalized_status == "FILLED":
                state["status"] = TradeStatus.ENTRY_FILLED_AWAITING_POSITION_SYNC.value
                state["exchange_entry_order_id"] = exchange_order.get("id")
                state["exchange_open_order_status"] = exchange_order.get("status")
                state["reconciled_at"] = utc_now_iso()
                state["intent_created_at_utc"] = (
                    state.get("intent_created_at_utc") or utc_now_iso()
                )
                with bot.lock:
                    bot.active_trades[trade_key] = state
                with bot.db_lock:
                    bot.brain.save_active_trade_state(trade_key, state)
                safe_pending_keys.add(trade_key)

        missing_in_exchange = sorted(
            ((db_keys - position_keys) - safe_pending_keys) - expired_keys
        )
        for trade_key in missing_in_exchange:
            state = db_snapshot.get(trade_key) or {}
            symbol = normalize_position_symbol((state or {}).get("symbol", trade_key))
            with bot.db_lock:
                bot.brain.save_error_snapshot(
                    symbol,
                    "LOST_IN_TRANSMISSION",
                    {"reconciliation_ts": utc_now_iso()},
                )
                bot.brain.delete_active_trade_state(trade_key)
            with bot.lock:
                if trade_key in bot.active_trades:
                    del bot.active_trades[trade_key]
            lost += 1

        # Integrity lock por discrepancia de balance
        try:
            exchange_balance = float(bot.get_current_balance() or 0.0)
        except Exception as error:
            bot.log(
                f"⚠️ Reconciliación: no se pudo obtener balance del exchange para integrity lock: {error}"
            )
            exchange_balance = 0.0
        local_balance = float(getattr(bot, "balance", 0.0) or 0.0)
        diff_pct = 0.0
        if exchange_balance > 0:
            diff_pct = abs(local_balance - exchange_balance) / exchange_balance * 100.0

        if diff_pct > 0.1:
            bot.integrity_lock_active = True
            bot.is_paused = True
            send_telegram_msg(
                f"🛑 *INTEGRITY LOCK*\nDiscrepancia balance {diff_pct:.3f}% (>0.1%).\n"
                f"Local: ${local_balance:.2f} | Exchange: ${exchange_balance:.2f}\n"
                f"Use /rebase_capital para reanclar capital."
            )
            bot.log(
                f"🛑 INTEGRITY_LOCK activado: diff={diff_pct:.3f}% local={local_balance:.2f} ex={exchange_balance:.2f}"
            )

        if adopted or lost or pending_open or intent_expired:
            bot.log(
                "🔁 Reconciliación bootstrap: "
                f"adoptadas={adopted} | pending_open={pending_open} | intent_expired={intent_expired} | lost_in_tx={lost}"
            )

    except Exception as e:
        bot.log(f"⚠️ Error en reconciliación de arranque: {e}")
        bot.log(traceback.format_exc())
        if not Config.PAPER_MODE:
            raise


def allocate_signal_timestamp() -> float:
    return utc_now().timestamp()


def recover_halt_if_exchange_consistent(
    bot, required_snapshots: int = 2
) -> tuple[bool, str]:
    """Release HALT only after repeated flat exchange snapshots.

    This is intentionally conservative: it only auto-recovers when there are no
    local real trades, no exchange positions, and balance is readable/positive.
    """
    required = max(1, int(required_snapshots or 1))
    with bot.lock:
        local_real_symbols = sorted(
            symbol
            for symbol, trade in (getattr(bot, "active_trades", {}) or {}).items()
            if isinstance(trade, dict) and not trade.get("is_shadow", False)
        )
    if local_real_symbols:
        bot._halt_recovery_state = {}
        return False, f"RECOVERY_BLOCKED_LOCAL_REAL: {', '.join(local_real_symbols)}"

    try:
        positions = bot.execution.fetch_positions()
    except Exception as error:
        bot._halt_recovery_state = {}
        return False, f"RECOVERY_BLOCKED_POSITIONS_UNREADABLE: {error}"

    if not isinstance(positions, list):
        bot._halt_recovery_state = {}
        return False, "RECOVERY_BLOCKED_POSITIONS_INVALID"

    exchange_symbols = []
    for pos in positions:
        if not isinstance(pos, dict):
            bot._halt_recovery_state = {}
            return False, "RECOVERY_BLOCKED_POSITION_INVALID"
        info = pos.get("info")
        info_amount = info.get("positionAmt") if isinstance(info, dict) else None
        raw_amounts = [
            value for value in (pos.get("contracts"), info_amount) if value is not None
        ]
        if not raw_amounts or any(isinstance(value, bool) for value in raw_amounts):
            bot._halt_recovery_state = {}
            return False, "RECOVERY_BLOCKED_POSITION_AMOUNT_INVALID"
        try:
            parsed_amounts = [float(value) for value in raw_amounts]
        except (TypeError, ValueError):
            bot._halt_recovery_state = {}
            return False, "RECOVERY_BLOCKED_POSITION_AMOUNT_INVALID"
        if any(not math.isfinite(value) for value in parsed_amounts):
            bot._halt_recovery_state = {}
            return False, "RECOVERY_BLOCKED_POSITION_AMOUNT_INVALID"
        if len(parsed_amounts) == 2 and not math.isclose(
            abs(parsed_amounts[0]), abs(parsed_amounts[1]), rel_tol=1e-8, abs_tol=1e-12
        ):
            bot._halt_recovery_state = {}
            return False, "RECOVERY_BLOCKED_POSITION_AMOUNT_CONTRADICTORY"
        parsed_amount = parsed_amounts[0]
        if abs(parsed_amount) > 0.0:
            symbol = normalize_position_symbol(pos.get("symbol", ""))
            if not symbol:
                bot._halt_recovery_state = {}
                return False, "RECOVERY_BLOCKED_POSITION_SYMBOL_INVALID"
            exchange_symbols.append(symbol)
    exchange_symbols = sorted(exchange_symbols)
    if exchange_symbols:
        bot._halt_recovery_state = {}
        return (
            False,
            f"RECOVERY_BLOCKED_EXCHANGE_EXPOSURE: {', '.join(exchange_symbols)}",
        )

    fetch_open_orders = getattr(bot.execution, "fetch_open_orders", None)
    if not callable(fetch_open_orders):
        bot._halt_recovery_state = {}
        return False, "RECOVERY_BLOCKED_OPEN_ORDERS_UNAVAILABLE"
    try:
        open_orders = fetch_open_orders()
    except Exception as error:
        bot._halt_recovery_state = {}
        return False, f"RECOVERY_BLOCKED_OPEN_ORDERS_UNREADABLE: {error}"
    if not isinstance(open_orders, list):
        bot._halt_recovery_state = {}
        return False, "RECOVERY_BLOCKED_OPEN_ORDERS_INVALID"
    if any(not isinstance(order, dict) for order in open_orders):
        bot._halt_recovery_state = {}
        return False, "RECOVERY_BLOCKED_OPEN_ORDER_INVALID"
    if open_orders:
        open_symbols = sorted(set(order.get("symbol", "") for order in open_orders))
        bot._halt_recovery_state = {}
        return False, f"RECOVERY_BLOCKED_OPEN_ORDERS: {', '.join(open_symbols)}"

    try:
        exchange_balance = float(bot.get_current_balance() or 0.0)
    except Exception as error:
        bot._halt_recovery_state = {}
        return False, f"RECOVERY_BLOCKED_BALANCE_UNREADABLE: {error}"
    if not math.isfinite(exchange_balance) or exchange_balance <= 0:
        bot._halt_recovery_state = {}
        return False, "RECOVERY_BLOCKED_BALANCE_NON_POSITIVE"

    fingerprint = {"exchange_flat": True, "balance": round(exchange_balance, 8)}
    state = getattr(bot, "_halt_recovery_state", {}) or {}
    attempts = int(state.get("attempts", 0) or 0) + 1
    max_attempts = int(Config.HALT_RECOVERY_MAX_ATTEMPTS or 5)
    if attempts > max_attempts:
        bot._halt_recovery_state = {
            "fingerprint": fingerprint,
            "count": int(state.get("count", 0) or 0),
            "attempts": attempts,
        }
        append_execution_event(
            bot,
            "HALT_RECOVERY_MAX_ATTEMPTS",
            {"attempts": attempts, "max_attempts": max_attempts},
        )
        bot._halt_recovery_state = {}
        return False, f"RECOVERY_BLOCKED_MAX_ATTEMPTS: {attempts}/{max_attempts}"

    if state.get("fingerprint") == fingerprint:
        count = int(state.get("count", 0) or 0) + 1
    else:
        count = 1
    bot._halt_recovery_state = {
        "fingerprint": fingerprint,
        "count": count,
        "attempts": attempts,
    }

    if count < required:
        return False, f"RECOVERY_PENDING_CONSISTENT_SNAPSHOTS: {count}/{required}"

    balance_lock = getattr(bot, "balance_lock", None)
    if balance_lock:
        with balance_lock:
            bot.balance = exchange_balance
            bot.daily_initial_balance = exchange_balance
    else:
        bot.balance = exchange_balance
        bot.daily_initial_balance = exchange_balance

    with bot.lock:
        bot.integrity_lock_active = False
        bot.halt_system_active = False
        bot.is_paused = False
        bot._halt_recovery_state = {
            "fingerprint": fingerprint,
            "count": count,
            "attempts": 0,
        }
    append_execution_event(
        bot,
        "HALT_RECOVERY_RELEASED",
        {"balance": exchange_balance, "snapshots": count},
    )
    return (
        True,
        f"RECOVERY_OK: exchange flat, balance=${exchange_balance:.2f}, snapshots={count}",
    )
