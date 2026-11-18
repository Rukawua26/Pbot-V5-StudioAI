from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

from config import Config
from core.runtime_metrics import append_runtime_metric
from core.time_utils import parse_datetime_utc


def _is_working_tree_dirty() -> bool:
    """Check if the git working tree has uncommitted changes."""
    try:
        import subprocess

        result = subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=5,
            cwd=str(Path(__file__).resolve().parents[1]),
        )
        return bool(result.stdout.strip())
    except Exception:
        return True  # fail-safe: assume dirty if check fails


_model_identity: dict[str, Any] = {
    "model_type": "UNKNOWN",
    "bootstrap_heuristic_mode": None,
}
_run_id = uuid4().hex[:12]


def enabled() -> bool:
    return bool(getattr(Config, "SHADOW_VALIDATION_ENABLED", False))


def _float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _optional_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed == parsed and abs(parsed) != float("inf") else None


def _config_values() -> dict[str, Any]:
    names = (
        "PAPER_MODE",
        "SHADOW_MIRROR_REAL_EXITS",
        "RISK_PER_TRADE_PERCENT",
        "MAX_RISK_USD",
        "MAX_OPEN_TRADES",
        "RISK_REWARD_FILTER_ENABLED",
        "MIN_RISK_REWARD_RATIO",
        "RISK_REWARD_HIGH_VOL_MIN_RATIO",
        "GLOBAL_MARKET_PROVIDER_ENABLED",
        "GLOBAL_FEAR_GREED_FILTER_ENABLED",
        "GLOBAL_BTC_DOM_FILTER_ENABLED",
        "SIGNAL_AGENT_OVERRIDE_ENABLED",
        "SIGNAL_AGENT_OVERRIDE_THRESHOLD",
        "FVG_TRACKER_ENABLED",
        "SIDE_PARITY_FILTER_ENABLED",
        "EMA_SLOPE_LOOKBACK",
        "HMM_RANGE_LEARNING_OVERRIDE_ENABLED",
    )
    return {name.lower(): getattr(Config, name, None) for name in names}


def _campaign_identity() -> dict[str, Any]:
    config_values = _config_values()
    encoded = json.dumps(
        config_values, sort_keys=True, separators=(",", ":"), default=str
    )
    return {
        "campaign": str(
            getattr(
                Config, "SHADOW_VALIDATION_CAMPAIGN", "shadow_macro_fvg_consensus_v1"
            )
        ),
        "config_fingerprint": hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:12],
        "code_version": str(os.getenv("SNIPER_CODE_VERSION", "unknown") or "unknown"),
        "code_dirty": _is_working_tree_dirty(),
        "runtime_mode": "PAPER"
        if bool(getattr(Config, "PAPER_MODE", True))
        else "REAL",
        "run_id": _run_id,
        **_model_identity,
    }


def append_shadow_validation_event(
    event: str, payload: Mapping[str, Any] | None = None
) -> None:
    if not enabled():
        return
    record = {**_campaign_identity(), "event": str(event)}
    if payload:
        record.update(dict(payload))
    append_runtime_metric("shadow_validation", record)


def emit_config_snapshot(bot=None) -> None:
    if bot is not None:
        _model_identity.update(
            {
                "model_type": str(getattr(bot, "ghost_model_type", "OFF") or "OFF"),
                "bootstrap_heuristic_mode": bool(
                    getattr(bot, "bootstrap_heuristic_mode", True)
                ),
            }
        )
    append_shadow_validation_event(
        "config_snapshot",
        {
            "config_values": _config_values(),
            "shadow_mirror_real_exits": bool(Config.SHADOW_MIRROR_REAL_EXITS),
            "global_market_provider_enabled": bool(
                getattr(Config, "GLOBAL_MARKET_PROVIDER_ENABLED", False)
            ),
            "global_fear_greed_filter_enabled": bool(
                getattr(Config, "GLOBAL_FEAR_GREED_FILTER_ENABLED", True)
            ),
            "global_btc_dom_filter_enabled": bool(
                getattr(Config, "GLOBAL_BTC_DOM_FILTER_ENABLED", True)
            ),
            "global_fear_veto_threshold": _int(
                getattr(Config, "GLOBAL_FEAR_VETO_THRESHOLD", 20), 20
            ),
            "global_btc_dom_boost_threshold": _float(
                getattr(Config, "GLOBAL_BTC_DOM_BOOST_THRESHOLD", 65.0), 65.0
            ),
            "signal_agent_override_enabled": bool(
                getattr(Config, "SIGNAL_AGENT_OVERRIDE_ENABLED", True)
            ),
            "signal_agent_override_threshold": _float(
                getattr(Config, "SIGNAL_AGENT_OVERRIDE_THRESHOLD", 15.0), 15.0
            ),
            "fvg_tracker_enabled": bool(getattr(Config, "FVG_TRACKER_ENABLED", False)),
        },
    )


def emit_filter_decision(
    symbol: str,
    side: str,
    filter_passed: bool,
    filter_reason: str,
    prob_final: float,
    ctx: Mapping[str, Any] | None,
) -> None:
    ctx = ctx or {}
    append_shadow_validation_event(
        "filter_decision",
        {
            "symbol": symbol,
            "side": side,
            "filter_passed": bool(filter_passed),
            "filter_reason": str(filter_reason or ""),
            "prob_final": _float(prob_final),
            "fear_greed_index": _int(ctx.get("fear_greed_index"), 50),
            "btc_dominance": _float(ctx.get("btc_dominance")),
            "macro_boost_reason": str(ctx.get("macro_boost_reason") or ""),
            "agent_direction_score": _float(ctx.get("agent_direction_score")),
            "agent_signal_override": bool(ctx.get("agent_signal_override", False)),
            "base_trend": str(ctx.get("base_trend") or ""),
            "trend": str(ctx.get("trend") or ""),
            "ema_9": _float(ctx.get("ema_9")),
            "ema_21": _float(ctx.get("ema_21")),
            "ema_50": _float(ctx.get("ema")),
            "ema_fast_spread": _float(ctx.get("ema_fast_spread")),
            "ema_compression": _float(ctx.get("ema_compression")),
            "ema50_slope": _float(ctx.get("ema50_slope")),
        },
    )


def _normalized_open_time(value: Any) -> str:
    try:
        return parse_datetime_utc(value).isoformat()
    except (TypeError, ValueError):
        return str(value)


def _trade_uid(trade: Mapping[str, Any]) -> str:
    """Identify the persisted entry, never the close's timestamp or economics."""
    order_id = str(trade.get("entry_client_order_id") or "").strip()
    if order_id and order_id != str(trade.get("symbol") or "").strip():
        return f"entry:{order_id}"
    # Older active states have no client order ID. open_time survives storage
    # as ISO text and reloads as datetime; normalize both before hashing.
    # Without either field no unique identity exists: claim none, so the report
    # counts the close as legacy instead of merging distinct trades.
    opened = trade.get("open_time")
    if not opened:
        return ""
    opened = _normalized_open_time(opened)
    identity = json.dumps(
        [
            str(trade.get("symbol") or ""),
            str(trade.get("side") or ""),
            opened,
            _optional_float(trade.get("entry")),
        ],
        separators=(",", ":"),
    )
    return "open:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()


def emit_shadow_trade_closed(
    trade: Mapping[str, Any],
    reason: str,
    exit_price: float,
    pnl_usd: float,
    pnl_percent: float,
    mae_percent: float,
    mfe_percent: float,
    exit_reason: str,
    fees_usd: float | None = None,
    equity_before_usd: float | None = None,
    equity_after_usd: float | None = None,
) -> None:
    if not bool(trade.get("is_shadow", False)):
        return
    snapshot = trade.get("market_snapshot") if isinstance(trade, Mapping) else {}
    if not isinstance(snapshot, Mapping):
        snapshot = {}
    append_shadow_validation_event(
        "shadow_trade_closed",
        {
            "symbol": str(trade.get("symbol") or ""),
            "side": str(trade.get("side") or ""),
            "reason": str(reason),
            "exit_reason": str(exit_reason or "UNKNOWN"),
            "entry": _float(trade.get("entry")),
            "exit": _float(exit_price),
            "pnl_usd": _float(pnl_usd),
            "pnl_percent": _float(pnl_percent),
            "fees_usd": _optional_float(fees_usd),
            "fees_source": "estimated_virtual",
            "funding_cost_usd": _optional_float(trade.get("funding_cost_usd")),
            "entry_slippage_pct": _optional_float(trade.get("entry_slippage_pct")),
            "notional_usd": _optional_float(trade.get("size_usd")),
            "margin_used_usd": _optional_float(trade.get("margin_used")),
            "equity_before_usd": _optional_float(equity_before_usd),
            "equity_after_usd": _optional_float(equity_after_usd),
            "equity_curve_source": (
                "simulated_wallet_settlement"
                if equity_before_usd is not None and equity_after_usd is not None
                else None
            ),
            "trade_uid": _trade_uid(trade),
            "open_time": (
                _normalized_open_time(trade["open_time"])
                if trade.get("open_time")
                else None
            ),
            "trade_key": str(trade.get("trade_key") or ""),
            "trade_instance_id": str(
                trade.get("entry_client_order_id") or trade.get("trade_key") or ""
            ),
            "mae_percent": _float(mae_percent),
            "mfe_percent": _float(mfe_percent),
            "entry_confidence": _float(trade.get("entry_confidence")),
            "market_regime": str(
                trade.get("market_regime") or snapshot.get("regime") or ""
            ),
            "fear_greed_index": _int(snapshot.get("fear_greed_index"), 50),
            "btc_dominance": _float(snapshot.get("btc_dominance")),
            "agent_signal_override": bool(snapshot.get("agent_signal_override", False)),
            "agent_direction_score": _float(snapshot.get("agent_direction_score")),
        },
    )


def emit_fvg_cycle(
    symbols_scanned: int, new_gaps: int, active_gaps: list[dict]
) -> None:
    status_counts: dict[str, int] = {}
    for gap in active_gaps:
        status = str(gap.get("status") or "UNKNOWN")
        status_counts[status] = status_counts.get(status, 0) + 1
    append_shadow_validation_event(
        "fvg_cycle",
        {
            "symbols_scanned": int(symbols_scanned),
            "new_gaps": int(new_gaps),
            "active_total": len(active_gaps),
            "status_counts": status_counts,
        },
    )


def emit_scan_cycle(
    duration_ms: float, candidates: int, heavy_analysis_calls: int
) -> None:
    append_shadow_validation_event(
        "scan_cycle",
        {
            "duration_ms": _float(duration_ms),
            "candidates": int(candidates),
            "heavy_analysis_calls": int(heavy_analysis_calls),
        },
    )
