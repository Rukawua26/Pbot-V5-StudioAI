import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import stat
import threading
import time
from collections import deque

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core.learning_paths import DEFAULT_DB_PATH
from tools.intelligence.report_builder import (
    build_postmortem_report,
    generate_full_intelligence_cycle,
    read_report_artifact,
)
from tools.intelligence.storage import (
    ensure_intelligence_tables,
    fetch_trade_annotations,
    list_advisory_snapshots,
)

API_KEY = os.getenv("SNIPER_API_KEY")
if not API_KEY:
    raise RuntimeError(
        "SNIPER_API_KEY no configurada. Establece una clave segura para el dashboard API."
    )
if len(API_KEY) < 16:
    raise RuntimeError("SNIPER_API_KEY debe tener al menos 16 caracteres.")
CONTROL_API_KEY = os.getenv("SNIPER_CONTROL_API_KEY") or API_KEY
if len(CONTROL_API_KEY) < 16:
    raise RuntimeError("SNIPER_CONTROL_API_KEY debe tener al menos 16 caracteres.")
READ_SESSION_COOKIE = "sniper_dashboard_read_session"
READ_SESSION_TOKEN = hmac.new(
    API_KEY.encode("utf-8"), b"sniper-dashboard-read-session-v1", hashlib.sha256
).hexdigest()
CONTROL_SESSION_COOKIE = "sniper_dashboard_control_session"
CONTROL_SESSION_TOKEN = hmac.new(
    CONTROL_API_KEY.encode("utf-8"),
    b"sniper-dashboard-control-session-v1",
    hashlib.sha256,
).hexdigest()
STATE_FILE = "/dev/shm/sniper_state.json"
CMD_DIR = "/dev/shm/sniper_cmd"
LOG_FILE = "sniper.log"
STATIC_DIR = os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "dashboard", "static"
)
DB_PATH = DEFAULT_DB_PATH
EXEC_EVENTS_PATH = os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "logs", "execution_events.jsonl"
)
ALLOWED_ORIGINS = os.getenv("SNIPER_DASHBOARD_ORIGINS", "http://127.0.0.1:8000").split(
    ","
)
ALLOWED_COMMANDS = frozenset(
    {
        "/pause",
        "/resume",
        "/panic",
        "/recover_halt",
        "/rebase_capital",
        "/sync_wallet",
        "/scan",
        "/force_shadow",
        "/reset",
    }
)
RATE_LIMIT_REQUESTS = int(os.getenv("SNIPER_DASHBOARD_RATE_LIMIT_REQUESTS", "240"))
RATE_LIMIT_WINDOW_SECONDS = int(
    os.getenv("SNIPER_DASHBOARD_RATE_LIMIT_WINDOW_SECONDS", "60")
)
MAX_BODY_BYTES = 64 * 1024
_rate_limit_state: dict[str, list[float]] = {}
_rate_limit_lock = threading.Lock()

app = FastAPI(title="Sniper AI API")
ensure_intelligence_tables(DB_PATH)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in ALLOWED_ORIGINS if origin.strip()],
    allow_headers=["*"],
    allow_methods=["*"],
)

# Assets estaticos del dashboard (`operational.css`/`operational.js`). El mount
# solo cubre el prefijo `/static`, asi que no puede tapar la ruta `/`.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _clamp_limit(value: int, default: int = 100, maximum: int = 500) -> int:
    try:
        raw = int(value)
    except (TypeError, ValueError):
        raw = default
    return max(1, min(raw, maximum))


def _check_rate_limit(client_ip: str) -> None:
    now = time.time()
    with _rate_limit_lock:
        timestamps = [
            ts
            for ts in _rate_limit_state.get(client_ip, [])
            if now - ts < RATE_LIMIT_WINDOW_SECONDS
        ]
        if len(timestamps) >= RATE_LIMIT_REQUESTS:
            raise HTTPException(429, "Rate limit exceeded")
        timestamps.append(now)
        _rate_limit_state[client_ip] = timestamps


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    client_ip = request.client.host if request.client else "unknown"
    try:
        _check_rate_limit(client_ip)
    except HTTPException as error:
        return JSONResponse(
            {"detail": error.detail},
            status_code=error.status_code,
            headers={"Retry-After": str(RATE_LIMIT_WINDOW_SECONDS)},
        )
    content_length = request.headers.get("content-length")
    try:
        body_size = int(content_length) if content_length else 0
    except ValueError:
        body_size = MAX_BODY_BYTES + 1
    if body_size > MAX_BODY_BYTES:
        return JSONResponse({"detail": "Request body too large"}, status_code=413)
    response: Response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


class Command(BaseModel):
    action: str = Field(min_length=1, max_length=64)


def verify_key(req: Request):
    supplied = str(req.headers.get("X-API-Key") or "")
    cookie = str(req.cookies.get(READ_SESSION_COOKIE) or "")
    if not (
        hmac.compare_digest(supplied, API_KEY)
        or hmac.compare_digest(cookie, READ_SESSION_TOKEN)
    ):
        raise HTTPException(401, "Unauthorized")


def verify_control_key(req: Request):
    if not CONTROL_API_KEY:
        raise HTTPException(503, "Dashboard control API key not configured")
    headers = getattr(req, "headers", {}) or {}
    cookies = getattr(req, "cookies", {}) or {}
    supplied = str(headers.get("X-Control-API-Key") or "")
    cookie = str(cookies.get(CONTROL_SESSION_COOKIE) or "")
    if (supplied and hmac.compare_digest(supplied, CONTROL_API_KEY)) or (
        cookie and hmac.compare_digest(cookie, CONTROL_SESSION_TOKEN)
    ):
        return
    raise HTTPException(401, "Unauthorized")


def _ensure_safe_cmd_dir() -> None:
    os.makedirs(CMD_DIR, mode=0o700, exist_ok=True)
    st = os.lstat(CMD_DIR)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise HTTPException(500, "Unsafe command directory")
    if st.st_uid != os.getuid():
        raise HTTPException(500, "Unsafe command directory owner")
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise HTTPException(500, "Unsafe command directory permissions")


@app.get("/")
def index():
    path = os.path.join(STATIC_DIR, "index.html")
    if not os.path.exists(path):
        raise HTTPException(404, "Dashboard HTML not found")
    response = FileResponse(path)
    response.set_cookie(
        READ_SESSION_COOKIE,
        READ_SESSION_TOKEN,
        httponly=True,
        samesite="strict",
        max_age=12 * 60 * 60,
    )
    return response


@app.post("/api/v1/session/control")
def create_control_session(req: Request):
    """Exchange an explicit X-Control-API-Key header for a control-only cookie."""
    supplied = str(req.headers.get("X-Control-API-Key") or "")
    if not supplied or not hmac.compare_digest(supplied, CONTROL_API_KEY):
        raise HTTPException(401, "Unauthorized")
    response = JSONResponse({"ok": True})
    response.set_cookie(
        CONTROL_SESSION_COOKIE,
        CONTROL_SESSION_TOKEN,
        httponly=True,
        samesite="strict",
        max_age=12 * 60 * 60,
    )
    return response


@app.get("/api/v1/health")
def health():
    """Healthcheck avanzado: verifica freshness del snapshot, flags criticos y estado runtime.

    No requiere API key para que Docker/healthcheck pueda sondearlo sin credenciales.
    """
    if not os.path.exists(STATE_FILE):
        return JSONResponse(
            {
                "status": "unhealthy",
                "reason": "NO_SNAPSHOT",
                "state_age_s": None,
                "ws_reconciliation_in_progress": False,
                "halt_system_active": False,
            },
            status_code=503,
        )

    try:
        snapshot_ts = os.path.getmtime(STATE_FILE)
        state_age_s = round(time.time() - snapshot_ts, 1)
    except OSError:
        return JSONResponse(
            {
                "status": "unhealthy",
                "reason": "STAT_ERROR",
                "state_age_s": None,
            },
            status_code=503,
        )

    ws_flag = False
    halt_flag = False
    circuit_flag = False
    paused_flag = False
    try:
        with open(STATE_FILE) as f:
            state = json.load(f)
            ws_flag = bool(state.get("ws_reconciliation_in_progress", False))
            halt_flag = bool(state.get("halt_system_active", False))
            circuit_flag = bool(state.get("circuit_breaker_active", False))
            paused_flag = bool(state.get("is_paused", False))
    except (json.JSONDecodeError, OSError):
        return JSONResponse(
            {
                "status": "unhealthy",
                "reason": "SNAPSHOT_CORRUPT",
                "state_age_s": state_age_s,
            },
            status_code=503,
        )

    if state_age_s > 10.0:
        status = "unhealthy"
        reason = "STALE_SNAPSHOT"
    elif state_age_s > 3.0 or halt_flag or circuit_flag:
        status = "degraded"
        reason = "STALE_OR_PROTECTION_ACTIVE"
    else:
        status = "healthy"
        reason = "OK"

    return {
        "status": status,
        "reason": reason,
        "state_age_s": state_age_s,
        "ws_reconciliation_in_progress": ws_flag,
        "halt_system_active": halt_flag,
        "circuit_breaker_active": circuit_flag,
        "is_paused": paused_flag,
        "timestamp": time.time(),
    }


@app.get("/api/v1/state")
def get_state(_=Depends(verify_key)):
    if not os.path.exists(STATE_FILE):
        raise HTTPException(503, "State not available")
    with open(STATE_FILE) as f:
        data = json.load(f)
    data["state_age_s"] = round(time.time() - os.path.getmtime(STATE_FILE), 1)
    return data


@app.get("/api/v1/consensus")
def get_consensus(limit: int = 50, _=Depends(verify_key)):
    limit = _clamp_limit(limit, default=50, maximum=100)
    if not os.path.exists(STATE_FILE):
        raise HTTPException(503, "State not available")
    with open(STATE_FILE) as f:
        data = json.load(f)
    consensus = data.get("consensus") or {}
    rounds = list(consensus.get("rounds") or [])[:limit]
    risk_summary = consensus.get("risk_summary") or {
        "halt_active": bool(data.get("halt_system_active", False)),
        "integrity_lock": bool(data.get("integrity_lock_active", False)),
        "circuit_breaker": bool(data.get("circuit_breaker_active", False)),
        "paused": bool(data.get("is_paused", False)),
        "ws_reconciliation_in_progress": bool(
            data.get("ws_reconciliation_in_progress", False)
        ),
    }
    return {
        "latest": rounds[0] if rounds else None,
        "rounds": rounds,
        "total": len(rounds),
        "risk_summary": risk_summary,
        "state_age_s": round(time.time() - os.path.getmtime(STATE_FILE), 1),
    }


@app.get("/api/v1/ttf_candles/{symbol:path}")
def get_ttf_candles(symbol: str, _=Depends(verify_key)):
    """Retorna las velas de 1H, 5M y 1M procesadas para el visor Triple Timeframe Cockpit."""
    try:
        import pandas as pd
        import ccxt
        from core.strategy.triple_tf.bias_1h import evaluate_bias_1h, compute_ema
        from core.strategy.triple_tf.structure_5m import evaluate_structure_5m
        from core.strategy.triple_tf.trigger_1m import evaluate_trigger_1m

        clean_symbol = symbol.upper().replace("-", "/")
        exchange = ccxt.binance(
            {"enableRateLimit": True, "options": {"defaultType": "future"}}
        )

        ohlcv_1h = exchange.fetch_ohlcv(clean_symbol, "1h", limit=60)
        ohlcv_5m = exchange.fetch_ohlcv(clean_symbol, "5m", limit=60)
        ohlcv_1m = exchange.fetch_ohlcv(clean_symbol, "1m", limit=60)

        df_1h = pd.DataFrame(
            ohlcv_1h, columns=["time", "open", "high", "low", "close", "volume"]
        )
        df_5m = pd.DataFrame(
            ohlcv_5m, columns=["time", "open", "high", "low", "close", "volume"]
        )
        df_1m = pd.DataFrame(
            ohlcv_1m, columns=["time", "open", "high", "low", "close", "volume"]
        )

        for df in (df_1h, df_5m, df_1m):
            if df is not None and not df.empty:
                df["ema50"] = compute_ema(df["close"].astype(float), 50)

        bias_1h = evaluate_bias_1h(df_1h)
        struct_5m = evaluate_structure_5m(df_5m, bias_1h=bias_1h.bias)
        trigger_1m = evaluate_trigger_1m(
            df_1m, bias_1h=bias_1h.bias, setup_5m_valid=struct_5m.valid_setup
        )

        def _to_records(df):
            if df is None or df.empty:
                return []
            res = []
            for _, r in df.tail(60).iterrows():
                res.append(
                    {
                        "time": int(r["time"]),
                        "open": float(r["open"]),
                        "high": float(r["high"]),
                        "low": float(r["low"]),
                        "close": float(r["close"]),
                        "volume": float(r["volume"]),
                        "ema50": float(r["ema50"])
                        if "ema50" in r and pd.notna(r["ema50"])
                        else 0.0,
                    }
                )
            return res

        return {
            "symbol": clean_symbol,
            "bias_1h": {
                "bias": bias_1h.bias,
                "ema50": bias_1h.ema50,
                "slope_pct": bias_1h.slope_pct,
                "deceleration": bias_1h.deceleration,
                "rejection_side": bias_1h.rejection_side,
                "wick_ratio": bias_1h.wick_ratio,
                "reason": bias_1h.reason,
            },
            "structure_5m": {
                "valid_setup": struct_5m.valid_setup,
                "reason": struct_5m.reason,
                "swing_high": struct_5m.swing_high,
                "swing_low": struct_5m.swing_low,
                "suggested_sl": struct_5m.suggested_sl,
            },
            "trigger_1m": {
                "triggered": trigger_1m.triggered,
                "side": trigger_1m.side,
                "reason": trigger_1m.reason,
                "ema50": getattr(trigger_1m, "ema50_1m", 0.0),
            },
            "candles_1h": _to_records(df_1h),
            "candles_5m": _to_records(df_5m),
            "candles_1m": _to_records(df_1m),
        }
    except Exception as e:
        raise HTTPException(502, f"Failed to fetch TTF candles for {symbol}: {e}")


@app.get("/api/v1/logs")
def get_logs(lines: int = 50, _=Depends(verify_key)):
    lines = max(1, min(int(lines), 500))
    try:
        if not os.path.exists(LOG_FILE):
            return {"lines": []}
        with open(LOG_FILE, encoding="utf-8", errors="replace") as handle:
            return {
                "lines": [line.rstrip("\n") for line in deque(handle, maxlen=lines)]
            }
    except Exception as e:
        raise HTTPException(502, f"Log tail failed: {e}")


class TradeAction(BaseModel):
    symbol: str = Field(min_length=2, max_length=20)


def _is_valid_command(action: str) -> bool:
    action = action.strip()
    if action in ALLOWED_COMMANDS:
        return True
    parts = action.split(maxsplit=1)
    if len(parts) == 2:
        cmd, sym = parts[0], parts[1].strip().upper()
        if cmd in ("/close", "/close_trade", "/breakeven", "/be"):
            if re.match(r"^[A-Z0-9/_-]{2,20}$", sym):
                return True
    return False


def _dispatch_ipc_command(action: str) -> dict:
    _ensure_safe_cmd_dir()
    command_id = f"cmd-{time.time_ns():020d}-{os.getpid()}-{secrets.token_hex(16)}"
    path = os.path.join(CMD_DIR, f"{command_id}.json")
    data = {"commands": [{"action": action, "ts": time.time()}]}
    tmp = os.path.join(CMD_DIR, f"{command_id}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(tmp, flags, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    return {"ok": True, "status": "queued", "action": action, "id": command_id}


@app.post("/api/v1/command")
def send_command(cmd: Command, _=Depends(verify_control_key)):
    action = cmd.action.strip()
    if not _is_valid_command(action):
        raise HTTPException(400, "Command not allowed")
    return _dispatch_ipc_command(action)


@app.post("/api/v1/trade/close")
def close_trade_endpoint(cmd: TradeAction, _=Depends(verify_control_key)):
    sym = cmd.symbol.strip().upper()
    if not re.match(r"^[A-Z0-9/_-]{2,20}$", sym):
        raise HTTPException(400, "Invalid symbol")
    return _dispatch_ipc_command(f"/close {sym}")


@app.post("/api/v1/trade/breakeven")
def breakeven_trade_endpoint(cmd: TradeAction, _=Depends(verify_control_key)):
    sym = cmd.symbol.strip().upper()
    if not re.match(r"^[A-Z0-9/_-]{2,20}$", sym):
        raise HTTPException(400, "Invalid symbol")
    return _dispatch_ipc_command(f"/breakeven {sym}")


@app.post("/api/v1/scan")
def scan_endpoint(_=Depends(verify_control_key)):
    return _dispatch_ipc_command("/scan")


@app.post("/api/v1/sync")
def sync_endpoint(_=Depends(verify_control_key)):
    return _dispatch_ipc_command("/sync_wallet")


@app.get("/api/v1/config/env")
def get_config_env(_=Depends(verify_key)):
    return {"status": "ok", "configs": {}}


@app.get("/api/v1/intelligence/correlation")
def get_correlation(_=Depends(verify_key)):
    return {"matrix": {}, "pairs": []}


@app.get("/api/v1/intelligence/regimes")
def get_regimes(_=Depends(verify_key)):
    return {"regimes": []}


def _get_db():
    conn = sqlite3.connect(DB_PATH, timeout=5, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


@app.get("/api/v1/trades")
def get_trades(
    limit: int = 100,
    type: str = "all",
    date: str = "",
    start: str = "",
    end: str = "",
    _=Depends(verify_key),
):
    limit = _clamp_limit(limit)
    conn = _get_db()
    try:
        clauses: list[str] = []
        params: list = []

        if type == "real":
            clauses.append("is_shadow = ?")
            params.append(0)
        elif type == "shadow":
            clauses.append("is_shadow = ?")
            params.append(1)

        if date:
            clauses.append("substr(timestamp, 1, 10) = ?")
            params.append(date)
        elif start and end:
            clauses.append("timestamp >= ?")
            params.append(start)
            clauses.append("timestamp <= ?")
            params.append(end)
        elif start:
            clauses.append("timestamp >= ?")
            params.append(start)
        elif end:
            clauses.append("timestamp <= ?")
            params.append(end)

        where_clause = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        param_tuple = tuple(params)

        total = conn.execute(
            f"SELECT COUNT(*) FROM trades{where_clause}", param_tuple
        ).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM trades{where_clause} ORDER BY timestamp DESC LIMIT ?",
            param_tuple + (limit,),
        ).fetchall()
        trades = [{k: r[k] for k in r.keys()} for r in rows]
        return {"trades": trades, "total": total}
    finally:
        conn.close()


@app.get("/api/v1/trades/daily-summary")
def get_trades_daily_summary(date: str = "", type: str = "all", _=Depends(verify_key)):
    """Metricas agregadas para un dia exacto. Si no se pasa date, usa hoy UTC."""
    from datetime import UTC, datetime

    if not date:
        date = datetime.now(UTC).strftime("%Y-%m-%d")

    conn = _get_db()
    try:
        clauses = ["substr(timestamp, 1, 10) = ?"]
        params: list = [date]
        if type == "real":
            clauses.append("is_shadow = ?")
            params.append(0)
        elif type == "shadow":
            clauses.append("is_shadow = ?")
            params.append(1)
        where_clause = " WHERE " + " AND ".join(clauses)

        row = conn.execute(
            f"SELECT COUNT(*), "
            f"SUM(CASE WHEN pnl_percent > 0 THEN 1 ELSE 0 END), "
            f"SUM(CASE WHEN pnl_percent <= 0 THEN 1 ELSE 0 END), "
            f"COALESCE(ROUND(AVG(pnl_percent), 4), 0), "
            f"COALESCE(ROUND(AVG(CASE WHEN pnl_percent > 0 THEN pnl_percent END), 4), 0), "
            f"COALESCE(ROUND(AVG(CASE WHEN pnl_percent <= 0 THEN pnl_percent END), 4), 0), "
            f"COALESCE(ROUND(SUM(pnl), 4), 0), "
            f"SUM(CASE WHEN reason LIKE '%Hard SL%' THEN 1 ELSE 0 END), "
            f"SUM(CASE WHEN reason LIKE '%Trailing%' THEN 1 ELSE 0 END), "
            f"SUM(CASE WHEN reason LIKE '%Time Limit%' THEN 1 ELSE 0 END), "
            f"COALESCE(ROUND(AVG(mfe_percent), 4), 0), "
            f"COALESCE(ROUND(AVG(mae_percent), 4), 0) "
            f"FROM trades{where_clause}",
            tuple(params),
        ).fetchone()

        total = int(row[0] or 0)
        wins = int(row[1] or 0)
        losses = int(row[2] or 0)
        avg_pnl = float(row[3] or 0)
        avg_win = float(row[4] or 0)
        avg_loss = float(row[5] or 0)
        pnl_total = float(row[6] or 0)
        hard_sl = int(row[7] or 0)
        trailing = int(row[8] or 0)
        time_limit = int(row[9] or 0)
        avg_mfe = float(row[10] or 0)
        avg_mae = float(row[11] or 0)

        shadow_count = conn.execute(
            f"SELECT COUNT(*) FROM trades{where_clause} AND is_shadow = 1",
            tuple(params),
        ).fetchone()[0]
        real_count = total - shadow_count

        reason_rows = conn.execute(
            f"SELECT reason, COUNT(*) AS cnt, "
            f"SUM(CASE WHEN pnl_percent > 0 THEN 1 ELSE 0 END) AS wins "
            f"FROM trades{where_clause} GROUP BY reason ORDER BY cnt DESC LIMIT 10",
            tuple(params),
        ).fetchall()
        reasons = [
            {"reason": r[0] or "OTHER", "count": int(r[1]), "wins": int(r[2])}
            for r in reason_rows
        ]

        symbol_rows = conn.execute(
            f"SELECT symbol, COUNT(*) AS cnt, "
            f"COALESCE(ROUND(AVG(pnl_percent), 4), 0) AS avg_pnl "
            f"FROM trades{where_clause} GROUP BY symbol ORDER BY cnt DESC LIMIT 10",
            tuple(params),
        ).fetchall()
        symbols = [
            {"symbol": r[0], "count": int(r[1]), "avg_pnl": float(r[2])}
            for r in symbol_rows
        ]

        return {
            "date": date,
            "total": total,
            "wins": wins,
            "losses": losses,
            "win_rate": round((wins / total * 100), 1) if total > 0 else 0.0,
            "avg_pnl": avg_pnl,
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "pnl_total": pnl_total,
            "hard_sl": hard_sl,
            "trailing": trailing,
            "time_limit": time_limit,
            "avg_mfe": avg_mfe,
            "avg_mae": avg_mae,
            "shadow_count": shadow_count,
            "real_count": real_count,
            "reasons": reasons,
            "symbols": symbols,
        }
    finally:
        conn.close()


@app.get("/api/v1/trades/calendar")
def get_trades_calendar(
    year: int = 0, month: int = 0, type: str = "all", _=Depends(verify_key)
):
    """Agregados por dia para un mes. Defaults a mes actual UTC."""
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    year = int(year) if year else now.year
    month = int(month) if month else now.month
    if month < 1 or month > 12:
        month = now.month
    month_str = f"{year:04d}-{month:02d}"

    conn = _get_db()
    try:
        type_clause = ""
        type_params: list = []
        if type == "real":
            type_clause = " AND is_shadow = 0"
        elif type == "shadow":
            type_clause = " AND is_shadow = 1"

        rows = conn.execute(
            "SELECT substr(timestamp, 1, 10) AS day, "
            "COUNT(*) AS cnt, "
            "SUM(CASE WHEN pnl_percent > 0 THEN 1 ELSE 0 END) AS wins, "
            "SUM(CASE WHEN pnl_percent <= 0 THEN 1 ELSE 0 END) AS losses, "
            "COALESCE(ROUND(SUM(pnl), 4), 0) AS pnl_total, "
            "COALESCE(ROUND(AVG(pnl_percent), 4), 0) AS avg_pnl, "
            "SUM(CASE WHEN reason LIKE '%Hard SL%' THEN 1 ELSE 0 END) AS hard_sl "
            "FROM trades "
            "WHERE substr(timestamp, 1, 7) = ?" + type_clause + " "
            "GROUP BY day ORDER BY day ASC",
            (month_str, *type_params),
        ).fetchall()

        days = [
            {
                "date": r[0],
                "count": int(r[1]),
                "wins": int(r[2]),
                "losses": int(r[3]),
                "pnl_total": float(r[4]),
                "avg_pnl": float(r[5]),
                "hard_sl": int(r[6]),
                "win_rate": round((int(r[2]) / int(r[1]) * 100), 1)
                if int(r[1]) > 0
                else 0.0,
            }
            for r in rows
        ]
        return {"year": year, "month": month, "days": days}
    finally:
        conn.close()


@app.get("/api/v1/blocked")
def get_blocked(limit: int = 100, _=Depends(verify_key)):
    limit = _clamp_limit(limit)
    events = []
    if not os.path.exists(EXEC_EVENTS_PATH):
        return {"blocked": [], "total": 0}
    with open(EXEC_EVENTS_PATH) as f:
        for line in f:
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            ev = e.get("event", "")
            payload = e.get("payload", {})
            if ev == "FILTER_APPLIED" and not payload.get("filter_passed", True):
                events.append(
                    {
                        "ts": e["ts"],
                        "symbol": payload.get("symbol", ""),
                        "side": payload.get("side", ""),
                        "reason": payload.get("filter_reason", "UNKNOWN"),
                        "prob_final": payload.get("prob_final"),
                        "btc_regime": payload.get("btc_regime"),
                        "event_type": "FILTER",
                    }
                )
            elif ev == "RANGE_VETO":
                events.append(
                    {
                        "ts": e["ts"],
                        "symbol": payload.get("symbol", ""),
                        "side": payload.get("side", ""),
                        "reason": "RANGE_VETO",
                        "prob_final": None,
                        "btc_regime": payload.get("btc_regime"),
                        "event_type": "RANGE_VETO",
                    }
                )
            elif ev == "MTF_FILTER" and payload.get("reason", "").startswith(
                "MTF_VETO"
            ):
                events.append(
                    {
                        "ts": e["ts"],
                        "symbol": payload.get("symbol", ""),
                        "side": payload.get("side", ""),
                        "reason": payload.get("reason", "MTF_VETO"),
                        "prob_final": payload.get("prob_before"),
                        "btc_regime": None,
                        "event_type": "MTF_VETO",
                    }
                )
            elif ev == "MARKOV_REGIME_DECISION" and not payload.get(
                "filter_passed", True
            ):
                events.append(
                    {
                        "ts": e["ts"],
                        "symbol": payload.get("symbol", ""),
                        "side": payload.get("side", ""),
                        "reason": f"MARKOV_{payload.get('decision', 'VETO')}",
                        "prob_final": None,
                        "btc_regime": payload.get("btc_regime"),
                        "event_type": "MARKOV_VETO",
                    }
                )
    events.reverse()
    events = events[:limit]

    reason_counts = {}
    for ev in events:
        r = ev["reason"]
        reason_counts[r] = reason_counts.get(r, 0) + 1

    return {
        "blocked": events,
        "total": len(events),
        "reason_counts": [
            {"reason": k, "count": v}
            for k, v in sorted(reason_counts.items(), key=lambda x: -x[1])
        ],
    }


@app.get("/api/v1/trade-stats")
def get_trade_stats(_=Depends(verify_key)):
    conn = _get_db()
    try:
        total = conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
        wins = conn.execute("SELECT COUNT(*) FROM trades WHERE pnl > 0").fetchone()[0]
        losses = conn.execute("SELECT COUNT(*) FROM trades WHERE pnl < 0").fetchone()[0]
        shadow = conn.execute(
            "SELECT COUNT(*) FROM trades WHERE is_shadow = 1"
        ).fetchone()[0]
        real = conn.execute(
            "SELECT COUNT(*) FROM trades WHERE is_shadow = 0"
        ).fetchone()[0]
        return {
            "total": total,
            "wins": wins,
            "losses": losses,
            "win_rate": round((wins / total * 100), 1) if total > 0 else 0.0,
            "shadow": shadow,
            "real": real,
        }
    finally:
        conn.close()


@app.get("/api/v1/equity")
def get_equity(_=Depends(verify_key)):
    conn = _get_db()
    try:
        rows = conn.execute(
            "SELECT timestamp, balance FROM equity_history ORDER BY timestamp ASC"
        ).fetchall()
        return {"points": [{"ts": r[0], "balance": r[1]} for r in rows]}
    finally:
        conn.close()


@app.get("/api/v1/exec-events")
def get_exec_events(
    event_type: str = "", event_limit: int = 200, _=Depends(verify_key)
):
    event_limit = _clamp_limit(event_limit, default=200)
    if not os.path.exists(EXEC_EVENTS_PATH):
        return {"events": [], "total": 0}
    matches = []
    with open(EXEC_EVENTS_PATH) as f:
        for line in f:
            try:
                e = json.loads(line)
                if not event_type or e.get("event") == event_type:
                    matches.append(e)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
    matches.reverse()
    return {"events": matches[:event_limit], "total": len(matches)}


@app.get("/api/v1/intelligence/daily")
def get_intelligence_daily(_=Depends(verify_key)):
    report = read_report_artifact("daily_report.json")
    if report is None:
        raise HTTPException(404, "Daily intelligence report not available")
    return report


@app.get("/api/v1/intelligence/weekly")
def get_intelligence_weekly(_=Depends(verify_key)):
    report = read_report_artifact("weekly_report.json")
    if report is None:
        raise HTTPException(404, "Weekly intelligence report not available")
    return report


@app.get("/api/v1/intelligence/advisories")
def get_intelligence_advisories(
    advisory_type: str = "", limit: int = 20, _=Depends(verify_key)
):
    limit = _clamp_limit(limit, default=20)
    advisories = list_advisory_snapshots(
        DB_PATH, advisory_type=advisory_type, limit=limit
    )
    return {"advisories": advisories, "total": len(advisories)}


@app.get("/api/v1/intelligence/annotations")
def get_intelligence_annotations(
    trade_id: int | None = None, limit: int = 50, _=Depends(verify_key)
):
    limit = _clamp_limit(limit, default=50)
    annotations = fetch_trade_annotations(DB_PATH, trade_id=trade_id, limit=limit)
    return {"annotations": annotations, "total": len(annotations)}


@app.get("/api/v1/intelligence/postmortem/{trade_id}")
def get_intelligence_postmortem(trade_id: int, _=Depends(verify_key)):
    report = build_postmortem_report(trade_id, db_path=DB_PATH)
    if report is None:
        raise HTTPException(404, "Trade not found")
    return report


@app.post("/api/v1/intelligence/generate")
def generate_intelligence(_=Depends(verify_control_key)):
    result = generate_full_intelligence_cycle(db_path=DB_PATH)
    return {
        "ok": True,
        "daily_path": result.get("daily_path"),
        "weekly_path": result.get("weekly_path"),
        "advisories": len(result.get("advisories") or []),
    }
