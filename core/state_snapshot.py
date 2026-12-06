"""Snapshot de estado del bot para dashboard externo. Zero acoplamiento al bot.

Solo proyecta datos ya presentes en memoria; los saneadores vienen de
`core.trade_helpers` para no re-derivar reglas de negocio al leer el trade.
"""

import json
import logging
import os
import time

from config import Config
from core.trade_helpers import (
    exit_clock_offset_minutes,
    exit_recovery_gap_at,
    exit_recovery_gap_minutes,
    sl_exchange_order_id,
    sl_protection_source,
)

STATE_FILE = "/dev/shm/sniper_state.json"
_INTERVAL = 2.0
logger = logging.getLogger(__name__)


def _radar_entry(entry):
    return {
        "symbol": entry.get("symbol", "?"),
        "signal": entry.get("signal", "WAIT"),
        "prob": entry.get("ml_score", -1),
        "rsi": entry.get("rsi_val", 0),
        "trend": entry.get("trend_val", "N/A"),
        "result": entry.get("result", ""),
        "tier": entry.get("tier", "IRON"),
        "vol_24h": float(entry.get("vol_24h", 0.0) or 0.0),
        "rvol": float(entry.get("rvol", 1.0) or 1.0),
    }


def _pending_target_entry(symbol):
    return {
        "symbol": symbol,
        "signal": "WAIT",
        "prob": -1,
        "rsi": 0,
        "trend": "N/A",
        "result": "PENDIENTE",
        "tier": "TARGET",
        "vol_24h": 0.0,
        "rvol": 1.0,
    }


def _consensus_entry(entry):
    return {
        "ts": entry.get("ts", 0.0),
        "symbol": entry.get("symbol", "?"),
        "side": entry.get("side", "WAIT"),
        "mode": entry.get("mode", "NONE"),
        "prob_final": entry.get("prob_final", 0.0),
        "status": entry.get("status", "OBSERVED"),
        "reason": entry.get("reason", ""),
        "votes": entry.get("votes", {}),
        "weights": entry.get("weights", {}),
        "risk_gate": entry.get("risk_gate", {}),
        "model_version": entry.get("model_version", {}),
        "response_ms": entry.get("response_ms", -1.0),
    }


def _normalize_sentiment(raw):
    color_map = {
        "red": "red",
        "yellow": "yellow",
        "green": "green",
        "🔴": "red",
        "🟡": "yellow",
        "🟢": "green",
    }
    if isinstance(raw, (list, tuple)) and raw:
        label = str(raw[0] or "NEUTRAL")
        color = str(raw[1] or "").lower() if len(raw) > 1 else ""
    else:
        label = str(raw or "NEUTRAL")
        color = ""
    return {
        "label": label,
        "color": color_map.get(color, color_map.get(label[:1], "green")),
    }


def _collect_dashboard_stats(bot):
    try:
        with bot.db_lock:
            stats = bot.brain.get_stats()
        return {
            "shadow_win_rate": stats.get("shadow_win_rate"),
            "real_win_rate": stats.get("real_win_rate"),
            "total_real_trades": stats.get("total_trades", 0),
            "total_shadow_trades": stats.get("shadow_trades", 0),
        }
    except Exception as error:
        logger.debug("dashboard stats snapshot unavailable: %s", error)
        return {}


def _write_state_snapshot(bot):
    try:
        ts = time.time()
        mode = "REAL" if not Config.PAPER_MODE else "PAPER"
        balance_lock = getattr(bot, "balance_lock", None)
        if balance_lock:
            with balance_lock:
                bal = float(getattr(bot, "balance", 0.0) or 0.0)
                avail = float(getattr(bot, "available_balance", 0.0) or 0.0)
        else:
            bal = float(getattr(bot, "balance", 0.0) or 0.0)
            avail = float(getattr(bot, "available_balance", 0.0) or 0.0)
        with bot.lock:
            raw_trades = dict(getattr(bot, "active_trades", {}))
        real_trades = []
        shadow_trades = []
        for t in raw_trades.values():
            entry_price = float(t.get("entry_price") or t.get("entry") or 0.0)
            current_price = float(
                t.get("current_price") or t.get("last_price") or entry_price
            )
            sl_price = float(t.get("sl") or 0.0)
            tp_price = float(t.get("tp") or 0.0)
            size = float(t.get("size") or t.get("size_usd") or 0.0)
            pnl_pct = float(t.get("pnl_pct") or t.get("pnl") or 0.0)
            confidence = float(
                t.get("confidence")
                or t.get("current_confidence")
                or t.get("entry_confidence")
                or 0.0
            )
            peak_pnl = float(t.get("peak_pnl") or 0.0)
            open_time_raw = t.get("open_time") or t.get("entry_time")
            duration_s = 0.0
            if isinstance(open_time_raw, (int, float)):
                duration_s = max(0.0, round(ts - open_time_raw, 0))
            elif isinstance(open_time_raw, str):
                try:
                    from datetime import datetime

                    dt = datetime.fromisoformat(open_time_raw.replace("Z", "+00:00"))
                    duration_s = max(0.0, round(ts - dt.timestamp(), 0))
                except Exception:
                    duration_s = 0.0

            pnl_usd = float(
                t.get("pnl_usd") or (size * pnl_pct / 100.0 if size else 0.0)
            )

            t_dict = {
                "symbol": t.get("symbol", "?"),
                "side": t.get("side", "?"),
                "entry_price": round(float(entry_price or 0), 8),
                "current_price": round(float(current_price or 0), 8),
                "sl": round(float(sl_price or 0), 8),
                "tp": round(float(tp_price or 0), 8),
                "size": round(size, 2),
                "amount": round(float(t.get("amount") or 0.0), 4),
                "pnl_pct": round(pnl_pct, 2),
                "pnl_usd": round(pnl_usd, 2),
                "peak_pnl": round(peak_pnl, 2),
                "confidence": round(confidence, 1),
                "leverage": int(t.get("leverage") or 1),
                "duration_s": int(duration_s),
                "status": str(t.get("status") or "OPEN"),
                "is_shadow": bool(t.get("is_shadow", False)),
                # S4/S3: recuperacion y proteccion derivadas del propio trade.
                "clock_offset_minutes": exit_clock_offset_minutes(t),
                "recovery_gap_minutes": exit_recovery_gap_minutes(t),
                "recovery_gap_at": exit_recovery_gap_at(t),
                "sl_exchange_order_id": sl_exchange_order_id(t),
                "sl_protected_by": sl_protection_source(t),
            }
            if t_dict["is_shadow"]:
                shadow_trades.append(t_dict)
            else:
                real_trades.append(t_dict)
        daily_pnl_pct = 0.0
        daily_pnl_usd = 0.0
        daily_initial_balance = float(getattr(bot, "daily_initial_balance", 0.0) or 0.0)
        if bal > 0 and daily_initial_balance > 0:
            daily_pnl_pct = round(
                ((bal - daily_initial_balance) / daily_initial_balance) * 100, 2
            )
            daily_pnl_usd = round(bal - daily_initial_balance, 2)
        sentiment = _normalize_sentiment(getattr(bot, "current_sentiment", "NEUTRAL"))
        snapshot = {
            "ts": ts,
            "mode": mode,
            "balance": bal,
            "available_balance": avail,
            "daily_pnl_pct": daily_pnl_pct,
            "daily_pnl_usd": daily_pnl_usd,
            "halt_system_active": bool(getattr(bot, "halt_system_active", False)),
            "integrity_lock_active": bool(getattr(bot, "integrity_lock_active", False)),
            "circuit_breaker_active": bool(
                getattr(bot, "circuit_breaker_active", False)
            ),
            "is_paused": bool(getattr(bot, "is_paused", False)),
            "ws_reconciliation_in_progress": bool(
                getattr(bot, "ws_reconciliation_in_progress", False)
            ),
            "stop_requested": bool(getattr(bot, "stop_requested", False)),
            "active_trades_count": len(real_trades),
            "shadow_trades_count": len(shadow_trades),
            "active_trades": real_trades[:15],
            "shadow_trades": shadow_trades[:15],
            "regime": str(getattr(bot, "current_regime", "N/A")),
            "sentiment": sentiment["label"],
            "sentiment_color": sentiment["color"],
            "uptime_seconds": round(ts - getattr(bot, "_start_ts", ts), 1),
            "scanner_pairs": len(getattr(bot, "pairs_to_scan", [])),
            "guardian_stats": getattr(bot, "_guardian_stats", {}),
            "telemetry": _collect_dashboard_stats(bot),
        }
        slock = getattr(bot, "scanner_lock", None)
        history = getattr(bot, "scanner_history", [])
        targets = list(getattr(bot, "pairs_to_scan", []) or [])
        if slock and history:
            with slock:
                radar = [_radar_entry(e) for e in history[:100]]
        else:
            radar = [_radar_entry(e) for e in history[:100]]
        seen = {item["symbol"] for item in radar}
        for symbol in targets:
            if symbol in seen:
                continue
            radar.append(_pending_target_entry(symbol))
            seen.add(symbol)
            if len(radar) >= 100:
                break
        snapshot["radar"] = radar
        clock = getattr(bot, "consensus_lock", None)
        consensus_history = getattr(bot, "consensus_history", [])
        if clock and consensus_history:
            with clock:
                consensus = [_consensus_entry(e) for e in list(consensus_history)[:100]]
        else:
            consensus = [_consensus_entry(e) for e in list(consensus_history)[:100]]
        latest = consensus[0] if consensus else None
        snapshot["consensus"] = {
            "latest": latest,
            "rounds": consensus,
            "total": len(consensus),
            "risk_summary": {
                "halt_active": snapshot["halt_system_active"],
                "integrity_lock": snapshot["integrity_lock_active"],
                "circuit_breaker": snapshot["circuit_breaker_active"],
                "paused": snapshot["is_paused"],
                "ws_reconciliation_in_progress": snapshot[
                    "ws_reconciliation_in_progress"
                ],
            },
        }
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(snapshot, f)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, STATE_FILE)
    except Exception as error:
        logger.warning("state snapshot write failed: %s", error)


def start_state_snapshot_loop(bot):
    bot._start_ts = time.time()
    while getattr(bot, "is_running", True):
        _write_state_snapshot(bot)
        time.sleep(_INTERVAL)
