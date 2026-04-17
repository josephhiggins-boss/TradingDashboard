"""Unified Trading Dashboard -- FastAPI backend serving all bot data."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sqlite3
import sys
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Form, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.sessions import SessionMiddleware

BASE_DIR = Path(__file__).parent


def _load_dashboard_dotenv() -> None:
    """Load TradingDashboard/.env into os.environ (does not override existing)."""
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


_load_dashboard_dotenv()


def _session_secret() -> str:
    """Stable secret for signed session cookies (or set DASHBOARD_SESSION_SECRET, 32+ chars)."""
    s = os.environ.get("DASHBOARD_SESSION_SECRET", "").strip()
    if len(s) >= 32:
        return s
    u = os.environ.get("DASHBOARD_USER", "").strip()
    p = os.environ.get("DASHBOARD_PASSWORD", "").strip()
    if u and p:
        return hashlib.sha256(f"{u}:{p}:trading-dashboard-session".encode()).hexdigest()
    return secrets.token_hex(32)


def _session_https_only() -> bool:
    return os.environ.get("DASHBOARD_SESSION_HTTPS_ONLY", "false").strip().lower() in (
        "true",
        "1",
        "yes",
    )


_DEFAULT_FOREX_DATA = BASE_DIR.parent / "ForexTrader" / "data"
FOREX_DATA = Path(os.environ.get("DASHBOARD_FOREX_DATA", str(_DEFAULT_FOREX_DATA)))

FOREX_DB = FOREX_DATA / "trades.db"
FOREX_SENTIMENT_DB = FOREX_DATA / "sentiment.db"
FOREX_LLM_LOG = FOREX_DATA / "llm_trade_log.json"
FOREX_DECISION_LOG = FOREX_DATA / "decision_log.json"
FOREX_CONDITIONS = FOREX_DATA / "conditions.json"
FOREX_OPEN_POS = FOREX_DATA / "open_positions.json"
FOREX_BACKTEST = FOREX_DATA / "backtest_stats.json"
FOREX_POSITION_MONITOR_LOG = FOREX_DATA / "position_monitor_log.jsonl"
FOREX_POSITION_MONITOR_STATUS = FOREX_DATA / "position_monitor_status.json"
FOREX_CHART_CACHE = FOREX_DATA / "chart_cache"
FOREX_AGENT_PROPOSALS = FOREX_DATA / "agent_proposals.jsonl"
FOREX_AGENT_POSITIONS_DB = FOREX_DATA / "agent_positions.db"
FOREX_AGENT_HEARTBEAT = FOREX_DATA / "agent_loop_heartbeat.txt"
# Parquet caches the live-refresh job writes into (keyed by asset class).
AGENT_PARQUET_DUKASCOPY = FOREX_DATA / "dukascopy"
AGENT_PARQUET_EQUITIES = FOREX_DATA / "equities"
AGENT_PARQUET_CRYPTO = FOREX_DATA / "crypto_cache"
POLY_DB = Path(os.environ.get("DASHBOARD_POLY_DB", str(BASE_DIR.parent / "polymarket-copytrade" / "data" / "trades.db")))

OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
# Pull selected keys from ForexTrader/.env when they're not already in the
# dashboard environment. We do this for OPENAI_API_KEY (chat endpoint) and
# the MT5 credentials (broker_account endpoint below).
_FX_ENV_KEYS = ("OPENAI_API_KEY", "MT5_LOGIN", "MT5_PASSWORD", "MT5_SERVER", "MT5_PATH")
_fx_env = FOREX_DATA.parent / ".env"
if _fx_env.exists():
    for _line in _fx_env.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if not _line or _line.startswith("#") or "=" not in _line:
            continue
        _k, _, _v = _line.partition("=")
        _k = _k.strip()
        _v = _v.strip().strip('"').strip("'")
        if _k in _FX_ENV_KEYS and not os.environ.get(_k):
            os.environ[_k] = _v
            if _k == "OPENAI_API_KEY" and not OPENAI_API_KEY:
                OPENAI_API_KEY = _v

# Make the forextrader package importable so we can reuse mt5_bridge directly.
_FX_SRC = FOREX_DATA.parent / "src"
if _FX_SRC.exists() and str(_FX_SRC) not in sys.path:
    sys.path.insert(0, str(_FX_SRC))

app = FastAPI(title="Trading Dashboard")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class DashboardAuthMiddleware(BaseHTTPMiddleware):
    """Session cookie login (/login page) or HTTP Basic (API / scripts) when credentials are set."""

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        user = os.environ.get("DASHBOARD_USER", "").strip()
        password = os.environ.get("DASHBOARD_PASSWORD", "").strip()
        if not user or not password:
            return await call_next(request)

        path = request.url.path
        if path in ("/login", "/logout"):
            return await call_next(request)
        if request.method == "OPTIONS":
            return await call_next(request)

        sess = request.scope.get("session")
        if isinstance(sess, dict) and sess.get("dashboard_auth"):
            return await call_next(request)

        auth = request.headers.get("Authorization")
        if auth and auth.startswith("Basic "):
            try:
                decoded = base64.b64decode(auth[6:]).decode("utf-8")
                u, _, p = decoded.partition(":")
                if secrets.compare_digest(u, user) and secrets.compare_digest(p, password):
                    return await call_next(request)
            except Exception:
                pass

        accept = (request.headers.get("accept") or "").lower()
        wants_json = path.startswith("/api/") or "application/json" in accept
        if wants_json:
            return JSONResponse({"detail": "Not authenticated"}, status_code=401)

        return RedirectResponse(url="/login", status_code=302)


# SessionMiddleware must be added after DashboardAuthMiddleware so it runs first on each request.
app.add_middleware(DashboardAuthMiddleware)
app.add_middleware(
    SessionMiddleware,
    secret_key=_session_secret(),
    same_site="lax",
    https_only=_session_https_only(),
    max_age=60 * 60 * 24 * 7,
)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


def _query(db_path: Path, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    if not db_path.exists():
        return []
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def _query_one(db_path: Path, sql: str, params: tuple = ()) -> dict[str, Any] | None:
    rows = _query(db_path, sql, params)
    return rows[0] if rows else None


# ─── INDEX ───────────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def index():
    return FileResponse(BASE_DIR / "static" / "index.html")


_LOGIN_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Sign in — Trading Command Center</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@500;600;700&family=JetBrains+Mono:wght@500&display=swap" rel="stylesheet">
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
      font-family: 'Inter', system-ui, sans-serif;
      background: radial-gradient(ellipse 120% 80% at 50% -25%, rgba(0, 229, 160, 0.08) 0%, #0a0a0a 45%, #050505 100%);
      color: #e0e0e0;
    }}
    .card {{
      width: 100%; max-width: 380px; padding: 2rem 2rem 1.75rem;
      background: rgba(17, 17, 17, 0.95); border: 1px solid rgba(0, 229, 160, 0.12);
      border-radius: 14px; box-shadow: 0 24px 48px rgba(0,0,0,0.5);
    }}
    h1 {{ font-size: 1.15rem; font-weight: 700; margin: 0 0 0.35rem; letter-spacing: -0.02em; }}
    p.sub {{ margin: 0 0 1.5rem; font-size: 0.85rem; color: #666666; line-height: 1.45; }}
    label {{ display: block; font-size: 0.72rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.06em; color: #666666; margin-bottom: 0.35rem; }}
    input {{
      width: 100%; padding: 0.65rem 0.75rem; margin-bottom: 1rem;
      border-radius: 8px; border: 1px solid #1a1a1a;
      background: #0a0a0a; color: #e0e0e0; font-size: 0.95rem;
    }}
    input:focus {{ outline: none; border-color: rgba(0, 229, 160, 0.45); }}
    button {{
      width: 100%; padding: 0.75rem; margin-top: 0.25rem; border: none; border-radius: 8px;
      font-weight: 600; font-size: 0.95rem; cursor: pointer;
      background: #00e5a0; color: #0a0a0a;
    }}
    button:hover {{ filter: brightness(0.92); }}
    .err {{ font-size: 0.82rem; color: #ef4444; margin-bottom: 1rem; }}
    .hint {{ margin-top: 1.25rem; font-size: 0.75rem; color: #444444; text-align: center; line-height: 1.4; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>Trading Command Center</h1>
    <p class="sub">Sign in with the same username and password as your dashboard <code style="font-family:'JetBrains Mono',monospace;color:#00e5a0">.env</code>.</p>
    {error_block}
    <form method="post" action="/login" autocomplete="current-password">
      <label for="username">Username</label>
      <input id="username" name="username" type="text" required autocomplete="username" autofocus>
      <label for="password">Password</label>
      <input id="password" name="password" type="password" required autocomplete="current-password">
      <button type="submit">Open dashboard</button>
    </form>
    <p class="hint">Served from your machine via Cloudflare Tunnel or local network. Keep this URL private.</p>
  </div>
</body>
</html>"""


@app.get("/login", response_class=HTMLResponse)
async def login_get(request: Request) -> Response:
    user = os.environ.get("DASHBOARD_USER", "").strip()
    pwd = os.environ.get("DASHBOARD_PASSWORD", "").strip()
    if not user or not pwd:
        return RedirectResponse(url="/", status_code=302)
    sess = request.scope.get("session")
    if isinstance(sess, dict) and sess.get("dashboard_auth"):
        return RedirectResponse(url="/", status_code=302)
    err = request.query_params.get("e")
    error_block = '<p class="err">Invalid username or password.</p>' if err else ""
    return HTMLResponse(_LOGIN_HTML.format(error_block=error_block))


@app.post("/login")
async def login_post(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
) -> Response:
    user = os.environ.get("DASHBOARD_USER", "").strip()
    pwd = os.environ.get("DASHBOARD_PASSWORD", "").strip()
    if not user or not pwd:
        return RedirectResponse(url="/", status_code=302)
    ok_u = len(username) == len(user) and secrets.compare_digest(username, user)
    ok_p = len(password) == len(pwd) and secrets.compare_digest(password, pwd)
    if ok_u and ok_p:
        request.session["dashboard_auth"] = True
        return RedirectResponse(url="/", status_code=302)
    return RedirectResponse(url="/login?e=1", status_code=302)


@app.get("/logout")
async def logout_get(request: Request) -> Response:
    request.session.clear()
    return RedirectResponse(url="/login", status_code=302)


# ─── OVERVIEW ────────────────────────────────────────────────────────────────

@app.get("/api/overview")
async def overview():
    forex_stats = _query_one(FOREX_DB, """
        SELECT COUNT(*) as total,
               SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins,
               SUM(CASE WHEN pnl <= 0 THEN 1 ELSE 0 END) as losses,
               SUM(pnl) as total_pnl,
               AVG(pnl) as avg_pnl
        FROM trades WHERE status = 'closed'
    """) or {}

    poly_stats = _query_one(POLY_DB, """
        SELECT COUNT(*) as total,
               SUM(CASE WHEN action='BUY' THEN 1 ELSE 0 END) as buys,
               SUM(CASE WHEN status='closed' THEN 1 ELSE 0 END) as closed,
               SUM(size_usdc) as volume
        FROM trades
    """) or {}

    poly_open_buys = set()
    poly_closed_tokens = set()
    poly_all = _query(POLY_DB, "SELECT action, token_id, size_usdc, status FROM trades ORDER BY id ASC")
    committed = 0.0
    for t in poly_all:
        tid = t.get("token_id", "")
        if t["action"] == "BUY" and t["status"] == "signal":
            if tid not in poly_closed_tokens:
                poly_open_buys.add(tid)
                committed += t.get("size_usdc") or 0
        elif t["action"] in ("SELL", "CLOSE") and t["status"] == "closed":
            poly_closed_tokens.add(tid)
            poly_open_buys.discard(tid)

    forex_all = _query_one(FOREX_DB, "SELECT COUNT(*) as cnt FROM trades") or {}
    forex_open = _query_one(FOREX_DB, "SELECT COUNT(*) as cnt FROM trades WHERE status = 'open'") or {}

    poly_pnl_data = _compute_poly_pnl()
    poly_realized = sum(t["pnl_usdc"] for t in poly_pnl_data)
    poly_wins = sum(1 for t in poly_pnl_data if t["pnl_usdc"] > 0)
    poly_losses = sum(1 for t in poly_pnl_data if t["pnl_usdc"] <= 0)

    return {
        "forex": {
            "total_trades": forex_stats.get("total") or 0,
            "wins": forex_stats.get("wins") or 0,
            "losses": forex_stats.get("losses") or 0,
            "total_pnl": round(forex_stats.get("total_pnl") or 0, 1),
            "avg_pnl": round(forex_stats.get("avg_pnl") or 0, 1),
            "total_signals": forex_all.get("cnt") or 0,
            "open_positions": forex_open.get("cnt") or 0,
        },
        "polymarket": {
            "total_signals": poly_stats.get("total") or 0,
            "buys": poly_stats.get("buys") or 0,
            "closed": poly_stats.get("closed") or 0,
            "volume_usdc": round(poly_stats.get("volume") or 0, 2),
            "open_positions": len(poly_open_buys),
            "committed_usdc": round(committed, 2),
            "budget_usdc": 100.0,
            "realized_pnl": round(poly_realized, 2),
            "pnl_wins": poly_wins,
            "pnl_losses": poly_losses,
        },
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


# ─── FOREX ───────────────────────────────────────────────────────────────────

@app.get("/api/forex/trades")
async def forex_trades(limit: int = 50):
    return _query(FOREX_DB, "SELECT * FROM trades ORDER BY id DESC LIMIT ?", (limit,))


@app.get("/api/forex/stats")
async def forex_stats():
    overall = _query_one(FOREX_DB, """
        SELECT COUNT(*) as total,
               SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins,
               SUM(CASE WHEN pnl <= 0 THEN 1 ELSE 0 END) as losses,
               SUM(pnl) as total_pnl,
               MAX(pnl) as best_trade,
               MIN(pnl) as worst_trade,
               MIN(ts) as first_trade,
               MAX(ts) as last_trade
        FROM trades WHERE status = 'closed'
    """) or {}

    by_symbol = _query(FOREX_DB, """
        SELECT symbol,
               COUNT(*) as trades,
               SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins,
               SUM(pnl) as pnl,
               AVG(pnl) as avg_pnl
        FROM trades WHERE status = 'closed'
        GROUP BY symbol ORDER BY pnl DESC
    """)

    all_trades = _query_one(FOREX_DB, "SELECT COUNT(*) as cnt FROM trades") or {}
    open_trades = _query_one(FOREX_DB, "SELECT COUNT(*) as cnt FROM trades WHERE status = 'open'") or {}

    return {
        "overall": overall,
        "by_symbol": by_symbol,
        "total_all": all_trades.get("cnt", 0),
        "open_count": open_trades.get("cnt", 0),
    }


@app.get("/api/forex/open")
async def forex_open():
    return _query(FOREX_DB, """
        SELECT * FROM trades WHERE status = 'open' ORDER BY id DESC
    """)


@app.get("/api/forex/symbols")
async def forex_symbols():
    rows = _query(FOREX_DB, "SELECT DISTINCT symbol FROM trades ORDER BY symbol")
    return [r["symbol"] for r in rows]


@app.get("/api/forex/trades_by_symbol")
async def forex_trades_by_symbol(symbol: str):
    return _query(FOREX_DB,
        "SELECT id, ts, side, price, sl, tp, pnl, status FROM trades WHERE symbol = ? ORDER BY id DESC LIMIT 50",
        (symbol,))


def _resolve_chart_cache_path(sym: str) -> Path | None:
    """Find ``chart_cache/{SYMBOL}_M15.json``; tolerate broker suffixes (``USDJPY.r``, etc.)."""
    su = sym.strip().upper()
    if not FOREX_CHART_CACHE.is_dir():
        return None
    exact = FOREX_CHART_CACHE / f"{su}_M15.json"
    if exact.is_file():
        return exact
    prefixed = sorted(FOREX_CHART_CACHE.glob(f"{su}*_M15.json"))
    if prefixed:
        for p in prefixed:
            if p.name == f"{su}_M15.json":
                return p
        return prefixed[0]
    for p in sorted(FOREX_CHART_CACHE.glob("*_M15.json")):
        stem = p.name[: -len("_M15.json")].upper()
        if stem == su:
            return p
    for p in sorted(FOREX_CHART_CACHE.glob("*_M15.json")):
        stem = p.name[: -len("_M15.json")].upper()
        if stem.startswith(su) and len(stem) <= len(su) + 4:
            return p
    return None


@app.get("/api/forex/chart_bars")
async def forex_chart_bars(symbol: str, interval: str = "15m") -> dict[str, Any]:
    """
    OHLC for the Entry/SL/TP chart: broker data from MT5 cache on disk.

    ForexTrader writes ``chart_cache/{SYMBOL}_M15.json`` while connected to MT5
    (same folder as ``trades.db`` — set ``DASHBOARD_FOREX_DATA`` on the dashboard).
    The TradingView embed above cannot draw lines; this feed matches your broker.
    """
    _ = interval  # only M15 is exported today; param kept for API compatibility
    sym = symbol.strip().upper()
    path = _resolve_chart_cache_path(sym)
    if path is None:
        return {
            "bars": [],
            "source": None,
            "interval": "M15",
            "updated_utc": None,
            "requested_interval": interval,
            "error": "no_mt5_cache",
            "hint": "Run ForexTrader with MT5 connected; it writes data/chart_cache/*.json under ForexTrader/data/. "
            "Restart the bot after updating so data/ is not created in the wrong folder (cwd).",
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        return {
            "bars": [],
            "source": "mt5",
            "interval": "M15",
            "updated_utc": None,
            "requested_interval": interval,
            "error": "read_failed",
            "detail": str(e)[:200],
        }

    bars = data.get("bars") if isinstance(data.get("bars"), list) else []
    return {
        "bars": bars,
        "source": data.get("source") or "mt5",
        "interval": data.get("timeframe") or "M15",
        "updated_utc": data.get("updated_utc"),
        "requested_interval": interval,
        "error": None if bars else "empty",
    }


@app.get("/api/forex/pnl_curve")
async def forex_pnl_curve():
    rows = _query(FOREX_DB, """
        SELECT ts, pnl FROM trades
        WHERE status = 'closed' ORDER BY id ASC
    """)
    cumulative = 0.0
    curve = []
    for r in rows:
        cumulative += r.get("pnl") or 0
        curve.append({"ts": r["ts"][:16], "pnl": round(cumulative, 1)})
    return curve


@app.get("/api/forex/by_strategy")
async def forex_by_strategy():
    return _query(FOREX_DB, """
        SELECT strategy,
               COUNT(*) as trades,
               SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins,
               SUM(CASE WHEN pnl <= 0 THEN 1 ELSE 0 END) as losses,
               SUM(pnl) as total_pnl,
               AVG(pnl) as avg_pnl,
               MAX(pnl) as best,
               MIN(pnl) as worst
        FROM trades WHERE status = 'closed' AND strategy IS NOT NULL
        GROUP BY strategy ORDER BY total_pnl DESC
    """)


@app.get("/api/forex/llm_log")
async def forex_llm_log():
    if not FOREX_LLM_LOG.exists():
        return {"trades": [], "summary": {}}
    try:
        data = json.loads(FOREX_LLM_LOG.read_text(encoding="utf-8"))
    except Exception:
        return {"trades": [], "summary": {}}

    trades = data if isinstance(data, list) else data.get("trades", [])
    # llm_trade_log.json uses llm_score (not confidence)
    scored = [t for t in trades if t.get("llm_score") is not None or t.get("confidence") is not None]
    wins = [t for t in scored if t.get("outcome") == "win"]
    losses = [t for t in scored if t.get("outcome") == "loss"]
    resolved = len(wins) + len(losses)
    pending_outcome = len(scored) - resolved

    def _bucket_source(t: dict[str, Any]) -> str:
        s = t.get("entry_source") or t.get("source")
        if s in ("live", "llm_backtest", "llm_iterative"):
            return str(s)
        return "unspecified"

    def _stats_for(rows: list[dict[str, Any]]) -> dict[str, int]:
        w = sum(1 for t in rows if t.get("outcome") == "win")
        l = sum(1 for t in rows if t.get("outcome") == "loss")
        r = w + l
        return {"resolved": r, "wins": w, "losses": l}

    by_source: dict[str, dict[str, int]] = {}
    for label in ("live", "llm_backtest", "llm_iterative", "unspecified"):
        sub = [t for t in scored if _bucket_source(t) == label]
        by_source[label] = _stats_for(sub)
    avg_score = sum(
        (t.get("llm_score") if t.get("llm_score") is not None else t.get("confidence") or 0)
        for t in scored
    ) / max(len(scored), 1)

    # Normalize for UI: expose confidence as alias of llm_score
    norm: list[dict[str, Any]] = []
    for t in scored[-30:]:
        row = dict(t)
        if row.get("confidence") is None and row.get("llm_score") is not None:
            row["confidence"] = row["llm_score"]
        norm.append(row)

    return {
        "trades": norm,
        "summary": {
            "total_scored": len(scored),
            "avg_confidence": round(avg_score, 1),
            "wins": len(wins),
            "losses": len(losses),
            "with_outcome": resolved,
            "pending_outcome": pending_outcome,
            "by_source": by_source,
        },
    }


@app.get("/api/forex/decisions")
async def forex_decisions(limit: int = 50):
    if not FOREX_DECISION_LOG.exists():
        return []
    try:
        data = json.loads(FOREX_DECISION_LOG.read_text(encoding="utf-8"))
        return data[-limit:][::-1]
    except Exception:
        return []


@app.get("/api/forex/conditions")
async def forex_conditions():
    if not FOREX_CONDITIONS.exists():
        return {}
    try:
        return json.loads(FOREX_CONDITIONS.read_text(encoding="utf-8"))
    except Exception:
        return {}


@app.get("/api/forex/open_live")
async def forex_open_live():
    if not FOREX_OPEN_POS.exists():
        return []
    try:
        return json.loads(FOREX_OPEN_POS.read_text(encoding="utf-8"))
    except Exception:
        return []


@app.get("/api/forex/position_monitor")
async def forex_position_monitor(limit: int = 80):
    """LLM open-position monitor: each evaluation (shadow or execute) from jsonl + status file."""
    status: dict[str, Any] = {}
    if FOREX_POSITION_MONITOR_STATUS.exists():
        try:
            status = json.loads(FOREX_POSITION_MONITOR_STATUS.read_text(encoding="utf-8"))
        except Exception:
            status = {}

    entries: list[dict[str, Any]] = []
    if FOREX_POSITION_MONITOR_LOG.exists():
        try:
            lines = FOREX_POSITION_MONITOR_LOG.read_text(encoding="utf-8").splitlines()
            for line in lines[-max(1, min(limit, 500)) :]:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        except Exception:
            pass

    return {
        "status": status,
        "entries": entries,
        "count": len(entries),
    }


@app.get("/api/forex/backtest_stats")
async def forex_backtest_stats():
    if not FOREX_BACKTEST.exists():
        return {}
    try:
        return json.loads(FOREX_BACKTEST.read_text(encoding="utf-8"))
    except Exception:
        return {}


@app.post("/api/chat")
async def chat_endpoint(request: Request):
    body = await request.json()
    question = body.get("question", "").strip()
    if not question:
        return {"answer": "Please provide a question."}

    api_key = OPENAI_API_KEY
    if not api_key:
        dotenv = Path(r"E:\Projects\ForexTrader\.env")
        if dotenv.exists():
            for line in dotenv.read_text().splitlines():
                if line.startswith("OPENAI_API_KEY="):
                    api_key = line.split("=", 1)[1].strip()
    if not api_key:
        return {"answer": "OpenAI API key not configured."}

    context_parts: list[str] = []
    try:
        if FOREX_CONDITIONS.exists():
            cond = json.loads(FOREX_CONDITIONS.read_text(encoding="utf-8"))
            context_parts.append(f"Regimes: {json.dumps(cond.get('regimes', {}))}")
            fg = cond.get("fear_greed", {})
            context_parts.append(f"Fear & Greed: {fg.get('value', '?')} ({fg.get('label', '?')})")
            cal = cond.get("calendar_events", [])
            if cal:
                context_parts.append(f"Calendar blocks: {json.dumps(cal)}")
            for s in cond.get("setups", [])[:12]:
                context_parts.append(
                    f"Setup {s['strategy']} {s['symbol']}: {s['readiness']}% ready - {json.dumps(s['conditions'])}"
                )
            biases = cond.get("sentiment_biases", {})
            if biases:
                context_parts.append(f"Sentiment biases: {json.dumps(biases)}")

        if FOREX_OPEN_POS.exists():
            positions = json.loads(FOREX_OPEN_POS.read_text(encoding="utf-8"))
            context_parts.append(f"Open positions ({len(positions)}): {json.dumps(positions)}" if positions else "No open positions.")

        if FOREX_DECISION_LOG.exists():
            decisions = json.loads(FOREX_DECISION_LOG.read_text(encoding="utf-8"))
            recent = decisions[-15:]
            if recent:
                context_parts.append(f"Recent supervisor decisions: {json.dumps(recent)}")

        if FOREX_POSITION_MONITOR_STATUS.exists():
            try:
                pm_st = json.loads(FOREX_POSITION_MONITOR_STATUS.read_text(encoding="utf-8"))
                context_parts.append(f"Position monitor (open-trade LLM): {json.dumps(pm_st)}")
            except Exception:
                pass
        if FOREX_POSITION_MONITOR_LOG.exists():
            try:
                pm_lines = FOREX_POSITION_MONITOR_LOG.read_text(encoding="utf-8").splitlines()[-10:]
                pm_ev = [json.loads(x) for x in pm_lines if x.strip()]
                if pm_ev:
                    context_parts.append(f"Recent position monitor evaluations: {json.dumps(pm_ev)}")
            except Exception:
                pass

        stats = _query_one(FOREX_DB, """
            SELECT COUNT(*) as total,
                   SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins,
                   SUM(CASE WHEN pnl <= 0 THEN 1 ELSE 0 END) as losses,
                   SUM(pnl) as total_pnl
            FROM trades WHERE status = 'closed'
        """)
        if stats and stats.get("total"):
            context_parts.append(
                f"Live trading stats: {stats['total']} closed trades, "
                f"{stats['wins']}W/{stats['losses']}L, {stats['total_pnl']:+.1f} pips total P&L"
            )

        if FOREX_BACKTEST.exists():
            bt = json.loads(FOREX_BACKTEST.read_text(encoding="utf-8"))
            combined = bt.get("combined", {})
            context_parts.append(
                f"Backtest: {combined.get('trades', 0)} trades, "
                f"{combined.get('win_rate', 0)}% WR, {combined.get('total_pips', 0):+.1f} pips, "
                f"PF {combined.get('profit_factor', 0)}"
            )
    except Exception:
        pass

    try:
        import openai
        client = openai.OpenAI(api_key=api_key, timeout=30.0)
        resp = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": (
                    "You are an AI trading assistant for a Forex bot on MetaTrader 5. "
                    "You have access to real-time market conditions, setup proximity scores, "
                    "supervisor decisions, open positions, and backtest stats. "
                    "Answer concisely and helpfully. Use data from context. "
                    "Format with markdown for readability."
                )},
                {"role": "user", "content": f"Context:\n{chr(10).join(context_parts)}\n\nQuestion: {question}"},
            ],
            max_tokens=600,
            temperature=0.3,
        )
        answer = resp.choices[0].message.content or "No response."
        return {"answer": answer}
    except Exception as e:
        return {"answer": f"Error: {str(e)[:200]}"}


# ─── POLYMARKET ──────────────────────────────────────────────────────────────

@app.get("/api/poly/trades")
async def poly_trades(limit: int = 50):
    return _query(POLY_DB, "SELECT * FROM trades ORDER BY id DESC LIMIT ?", (limit,))


@app.get("/api/poly/stats")
async def poly_stats():
    overall = _query_one(POLY_DB, """
        SELECT COUNT(*) as total,
               SUM(CASE WHEN action='BUY' THEN 1 ELSE 0 END) as buys,
               SUM(CASE WHEN action='SELL' OR action='CLOSE' THEN 1 ELSE 0 END) as sells,
               SUM(size_usdc) as volume,
               COUNT(DISTINCT market) as unique_markets,
               MIN(ts) as first_ts,
               MAX(ts) as last_ts
        FROM trades
    """) or {}

    by_source = _query(POLY_DB, """
        SELECT source, COUNT(*) as trades, SUM(size_usdc) as volume
        FROM trades WHERE source != '' GROUP BY source ORDER BY trades DESC
    """)

    return {"overall": overall, "by_source": by_source}


@app.get("/api/poly/markets")
async def poly_markets():
    return _query(POLY_DB, """
        SELECT market, COUNT(*) as trades,
               SUM(size_usdc) as volume,
               MIN(ts) as first_ts, MAX(ts) as last_ts
        FROM trades GROUP BY market ORDER BY last_ts DESC LIMIT 20
    """)


def _compute_poly_pnl() -> list[dict[str, Any]]:
    """Compute P&L for Polymarket by matching BUY signals with their CLOSE records.
    Uses stored pnl_usdc when available, otherwise computes from entry/exit prices."""
    buys = _query(POLY_DB, """
        SELECT id, ts, token_id, market, price, size_usdc, source
        FROM trades WHERE action = 'BUY' ORDER BY id ASC
    """)
    closes = _query(POLY_DB, """
        SELECT id, ts, token_id, market, price, size_usdc, reason, pnl_usdc
        FROM trades WHERE action = 'CLOSE' AND status = 'closed' ORDER BY id ASC
    """)

    buy_map: dict[str, dict] = {}
    for b in buys:
        buy_map.setdefault(b["token_id"], b)

    results = []
    for c in closes:
        b = buy_map.get(c["token_id"])
        if not b or b["price"] <= 0:
            continue

        stored_pnl = c.get("pnl_usdc")
        if stored_pnl is not None:
            pnl_usdc = round(stored_pnl, 2)
        else:
            pnl_pct = (c["price"] - b["price"]) / b["price"]
            pnl_usdc = round(b["size_usdc"] * pnl_pct, 2)

        results.append({
            "ts": c["ts"],
            "market": c["market"] or b["market"],
            "token_id": c["token_id"],
            "entry": b["price"],
            "exit": c["price"],
            "size_usdc": b["size_usdc"],
            "pnl_usdc": pnl_usdc,
            "source": b.get("source", ""),
        })
    return results


@app.get("/api/poly/pnl")
async def poly_pnl():
    trades = _compute_poly_pnl()
    if not trades:
        return {
            "total_pnl": 0, "wins": 0, "losses": 0, "total_closed": 0,
            "win_rate": 0, "best_trade": 0, "worst_trade": 0,
            "by_market": [], "trades": [], "curve": [],
        }

    total_pnl = sum(t["pnl_usdc"] for t in trades)
    wins = sum(1 for t in trades if t["pnl_usdc"] > 0)
    losses = sum(1 for t in trades if t["pnl_usdc"] <= 0)
    best = max(t["pnl_usdc"] for t in trades)
    worst = min(t["pnl_usdc"] for t in trades)

    market_pnl: dict[str, dict] = {}
    for t in trades:
        m = t["market"]
        if m not in market_pnl:
            market_pnl[m] = {"market": m, "trades": 0, "pnl": 0, "wins": 0}
        market_pnl[m]["trades"] += 1
        market_pnl[m]["pnl"] = round(market_pnl[m]["pnl"] + t["pnl_usdc"], 2)
        if t["pnl_usdc"] > 0:
            market_pnl[m]["wins"] += 1

    cumulative = 0.0
    curve = []
    for t in trades:
        cumulative += t["pnl_usdc"]
        curve.append({"ts": t["ts"][:16], "pnl": round(cumulative, 2)})

    return {
        "total_pnl": round(total_pnl, 2),
        "wins": wins,
        "losses": losses,
        "total_closed": len(trades),
        "win_rate": round(wins / max(len(trades), 1) * 100, 1),
        "best_trade": best,
        "worst_trade": worst,
        "by_market": sorted(market_pnl.values(), key=lambda x: x["pnl"], reverse=True),
        "trades": trades[-20:],
        "curve": curve,
    }


# ─── SENTIMENT ───────────────────────────────────────────────────────────────

# 5-minute TTL cache to avoid hammering Yahoo/BBC/alternative.me with the 15-second
# frontend polling cadence — frontend polls 4x/min, we refetch external RSS once/5min.
_SENTIMENT_CACHE: dict[str, Any] = {"result": None, "fetched_at": 0.0}
_SENTIMENT_TTL_S = 300


@app.get("/api/sentiment")
async def sentiment():
    import time as _time
    now = _time.time()
    if (_SENTIMENT_CACHE["result"] is not None
            and now - _SENTIMENT_CACHE["fetched_at"] < _SENTIMENT_TTL_S):
        cached = dict(_SENTIMENT_CACHE["result"])
        cached["_cache_age_s"] = int(now - _SENTIMENT_CACHE["fetched_at"])
        cached["_cache_ttl_s"] = _SENTIMENT_TTL_S
        return cached

    result: dict[str, Any] = {
        "fear_greed": None,
        "headlines": [],
        "llm_analysis": None,
        "llm_history": [],
    }

    try:
        http = httpx.Client(timeout=10.0, headers={"User-Agent": "TradingDashboard/1.0"})
        r = http.get("https://api.alternative.me/fng/?limit=7&format=json")
        if r.status_code == 200:
            data = r.json().get("data", [])
            result["fear_greed"] = {
                "current": data[0] if data else None,
                "history": data,
            }
        http.close()
    except Exception:
        pass

    try:
        http = httpx.Client(timeout=10.0, headers={"User-Agent": "TradingDashboard/1.0"}, follow_redirects=True)
        feeds = [
            ("https://feeds.finance.yahoo.com/rss/2.0/headline?s=EURUSD=X,GBPUSD=X,JPY=X,GC=F&region=US&lang=en-US", "Yahoo Finance"),
            ("https://feeds.bbci.co.uk/news/business/rss.xml", "BBC Business"),
        ]
        headlines = []
        for url, source in feeds:
            try:
                r = http.get(url)
                if r.status_code == 200:
                    root = ET.fromstring(r.text)
                    for item in list(root.iter("item"))[:15]:
                        title_el = item.find("title")
                        pub_el = item.find("pubDate")
                        if title_el is not None and title_el.text:
                            headlines.append({
                                "title": title_el.text.strip(),
                                "source": source,
                                "pubDate": pub_el.text.strip() if pub_el is not None and pub_el.text else "",
                            })
            except Exception:
                pass
        result["headlines"] = headlines[:25]
        http.close()
    except Exception:
        pass

    llm_latest = _query_one(FOREX_SENTIMENT_DB, "SELECT * FROM analyses ORDER BY id DESC LIMIT 1")
    if llm_latest:
        analysis_id = llm_latest["id"]
        biases = _query(FOREX_SENTIMENT_DB,
            "SELECT symbol, bias, confidence, reasoning FROM asset_biases WHERE analysis_id = ?",
            (analysis_id,))
        result["llm_analysis"] = {
            "summary": llm_latest.get("summary", ""),
            "timestamp": llm_latest.get("ts", ""),
            "risk_events": json.loads(llm_latest.get("risk_events") or "[]"),
            "asset_biases": biases,
        }

    llm_history = _query(FOREX_SENTIMENT_DB, "SELECT id, ts, summary FROM analyses ORDER BY id DESC LIMIT 10")
    result["llm_history"] = llm_history

    # Only cache when we got *something* from external sources — otherwise a momentary
    # RSS/F&G failure would pin an empty response for the full TTL window.
    if result["fear_greed"] or result["headlines"] or result["llm_analysis"]:
        _SENTIMENT_CACHE["result"] = result
        _SENTIMENT_CACHE["fetched_at"] = now
    return {**result, "_cache_age_s": 0, "_cache_ttl_s": _SENTIMENT_TTL_S}


# ─── AI AGENT ────────────────────────────────────────────────────────────────

_AGENT_ASSET_CLASSES = ("forex", "metals", "crypto", "equities", "indices")
_EQUITY_TICKERS = {"SPY", "QQQ", "AAPL", "MSFT", "GOOGL", "AMZN", "NVDA", "TSLA", "META"}
_INDEX_TICKERS = {"US30", "US500", "NAS100"}
_CRYPTO_PREFIXES = ("BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "AVAX", "ADA")


def _agent_asset_class(symbol: str) -> str:
    s = (symbol or "").upper()
    if s in _EQUITY_TICKERS: return "equities"
    if s in _INDEX_TICKERS: return "indices"
    if "XAU" in s or "XAG" in s or "XPT" in s: return "metals"
    if any(c in s for c in _CRYPTO_PREFIXES): return "crypto"
    return "forex"


def _tail_jsonl(path: Path, limit: int) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return records[-limit:][::-1] if limit else records[::-1]


def _agent_positions_rows(where: str = "", params: tuple = (),
                          limit: int | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM agent_positions"
    if where:
        sql += f" WHERE {where}"
    sql += " ORDER BY id DESC"
    if limit:
        sql += f" LIMIT {int(limit)}"
    return _query(FOREX_AGENT_POSITIONS_DB, sql, params)


def _agent_pip_size(symbol: str) -> float:
    """Pip size per symbol (matches ForexTrader/agents/trading_agent.py::_pip_size)."""
    s = (symbol or "").upper()
    if s in _EQUITY_TICKERS: return 0.01
    if "XAU" in s: return 0.10
    if "XAG" in s: return 0.010
    if "XPT" in s: return 0.10
    if "WTI" in s: return 0.01
    if s == "CUUSD": return 0.0001
    if s in ("NAS100", "UK100", "US30", "US500", "DE40", "JP225"): return 1.0
    if any(c in s for c in ("BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "AVAX", "ADA")): return 1.0
    if "JPY" in s: return 0.01
    return 0.0001


_AGENT_CLOSE_CACHE: dict[tuple[str, str], tuple[float, float, str]] = {}


def _agent_latest_close(symbol: str, tf: str = "H1") -> tuple[float | None, str | None]:
    """Return (close, bar_iso_ts) from the freshest parquet bar, or (None, None).

    Caches per (symbol, tf) keyed on parquet mtime — a stale read after the
    live-refresh job writes is impossible because mtime changes.
    """
    try:
        sym = (symbol or "").strip().upper()
        tf_up = (tf or "H1").strip().upper()
        if not sym:
            return None, None
        path, _ = _agent_parquet_path(sym, tf_up)
        if path is None or not path.exists():
            return None, None
        mtime = path.stat().st_mtime
        cached = _AGENT_CLOSE_CACHE.get((sym, tf_up))
        if cached and cached[0] == mtime:
            return cached[1], cached[2]
        import pandas as pd
        df = pd.read_parquet(path, columns=["close"])
        if df.empty:
            return None, None
        last_close = float(df["close"].iloc[-1])
        last_ts = df.index[-1]
        try:
            ts_iso = last_ts.isoformat() if hasattr(last_ts, "isoformat") else str(last_ts)
        except Exception:
            ts_iso = str(last_ts)
        _AGENT_CLOSE_CACHE[(sym, tf_up)] = (mtime, last_close, ts_iso)
        return last_close, ts_iso
    except Exception:
        return None, None


_AGENT_DEMO_BALANCE_EUR_FALLBACK = 100_000.0  # Vantage demo starts here


def _agent_live_balance_eur() -> float:
    """Balance for sizing live P&L. Reads the last MT5 snapshot cached by the
    broker_account endpoint; falls back to the constant if MT5 is unreachable
    or the snapshot hasn't been populated yet. The cache warms on first
    /api/agent/broker_account hit (dashboard polls it every 15s)."""
    try:
        cached = _BROKER_CACHE.get("data") if "_BROKER_CACHE" in globals() else None
        if cached and cached.get("connected"):
            bal = cached.get("account", {}).get("balance")
            if isinstance(bal, (int, float)) and bal > 0:
                return float(bal)
    except Exception:
        pass
    return _AGENT_DEMO_BALANCE_EUR_FALLBACK


def _agent_fill_live_pnl(rows: list[dict[str, Any]]) -> None:
    """For each open row with None pnl_pips, compute live pnl_pips + pnl_eur.

    Mutates rows in place. Adds `current_price` and `price_as_of` keys.
    At SL the trade loses exactly balance_eur * risk_pct/100 — balance is
    read from the live MT5 snapshot (Vantage demo, 100k EUR start) with a
    fallback to the constant if MT5 is unreachable. The returned field is
    still named `pnl_usd` for legacy schema reasons but carries EUR.
    """
    balance_eur = _agent_live_balance_eur()
    for r in rows:
        if (r.get("status") or "").lower() != "open":
            continue
        if r.get("pnl_pips") is not None:
            continue
        symbol = r.get("symbol") or ""
        entry = r.get("entry_price")
        stop_loss = r.get("stop_loss")
        direction = (r.get("direction") or "").lower()
        risk_pct = r.get("risk_pct") or 0.0
        if entry is None or stop_loss is None or direction not in ("long", "short"):
            continue
        close, ts = _agent_latest_close(symbol, "H1")
        if close is None:
            continue
        pip_size = _agent_pip_size(symbol)
        if not pip_size:
            continue
        sign = 1.0 if direction == "long" else -1.0
        pnl_pips = (close - float(entry)) / pip_size * sign
        sl_pips = abs(float(entry) - float(stop_loss)) / pip_size
        if sl_pips <= 0:
            continue
        risk_eur = balance_eur * float(risk_pct) / 100.0
        pnl_eur = pnl_pips * risk_eur / sl_pips
        r["pnl_pips"] = round(pnl_pips, 1)
        # Emit both: `pnl_eur` is the correct name; `pnl_usd` retained as a
        # one-release backcompat alias for any caller still reading the old key.
        r["pnl_eur"] = round(pnl_eur, 2)
        r["pnl_usd"] = round(pnl_eur, 2)
        r["current_price"] = close
        r["price_as_of"] = ts
        r["live_marked"] = True

    # Closed rows have `pnl_usd` persisted in SQLite — mirror to `pnl_eur` so
    # every row emitted by the API exposes the canonical currency-named field.
    for r in rows:
        if r.get("pnl_eur") is None and r.get("pnl_usd") is not None:
            r["pnl_eur"] = r["pnl_usd"]


@app.get("/api/agent/proposals")
async def agent_proposals(limit: int = 50):
    """Most recent agent cycles (one cycle = one jsonl record)."""
    return {"records": _tail_jsonl(FOREX_AGENT_PROPOSALS, limit)}


@app.get("/api/agent/positions")
async def agent_positions(status: str = "open", limit: int = 100):
    if status == "all":
        rows = _agent_positions_rows(limit=limit)
    elif status == "open":
        rows = _agent_positions_rows("status='open'", limit=limit)
    else:
        rows = _agent_positions_rows("status <> 'open'", limit=limit)
    _agent_fill_live_pnl(rows)
    return {"positions": rows, "status": status, "count": len(rows)}


@app.get("/api/agent/position/{position_id}")
async def agent_position_detail(position_id: int):
    rows = _agent_positions_rows("id = ?", (position_id,), limit=1)
    if rows:
        _agent_fill_live_pnl(rows)
        return rows[0]
    return JSONResponse({"error": "not_found"}, status_code=404)


_AGENT_PROMOTION_EXCLUDE = "(close_reason IS NULL OR close_reason <> 'paper_migration')"


@app.get("/api/agent/performance")
async def agent_performance():
    """Overall + confidence-calibration metrics over closed paper trades.

    Excludes `close_reason='paper_migration'` rows — those are the 5 legacy
    SQLite-only positions that were force-closed during the Pass 3 MT5 cutover
    (2026-04-17). Counting them would contaminate the promotion gate
    (CLAUDE.md §2: demo=paper does not relax statistical discipline).
    """
    closed = _agent_positions_rows(f"status <> 'open' AND {_AGENT_PROMOTION_EXCLUDE}", limit=10000)
    if not closed:
        return {"total_trades": 0, "by_confidence": [], "hit_rate": 0.0,
                "pf": 0.0, "avg_win_pips": 0.0, "avg_loss_pips": 0.0,
                "total_pnl_usd": 0.0}

    wins = [r for r in closed if (r.get("pnl_pips") or 0) > 0]
    losses = [r for r in closed if (r.get("pnl_pips") or 0) <= 0]
    total_win_pips = sum(r.get("pnl_pips") or 0 for r in wins)
    total_loss_pips = -sum(r.get("pnl_pips") or 0 for r in losses)
    avg_win = total_win_pips / len(wins) if wins else 0.0
    avg_loss = total_loss_pips / len(losses) if losses else 0.0
    pf = (total_win_pips / total_loss_pips) if total_loss_pips > 0 else 0.0
    hit_rate = len(wins) / len(closed) if closed else 0.0
    total_pnl_usd = sum(r.get("pnl_usd") or 0 for r in closed)

    by_conf: dict[str, dict[str, Any]] = {}
    for r in closed:
        k = r.get("confidence") or "unknown"
        bucket = by_conf.setdefault(k, {"confidence": k, "trades": 0,
                                        "wins": 0, "total_pips": 0.0})
        bucket["trades"] += 1
        if (r.get("pnl_pips") or 0) > 0:
            bucket["wins"] += 1
        bucket["total_pips"] += r.get("pnl_pips") or 0
    for b in by_conf.values():
        b["win_rate"] = round(b["wins"] / b["trades"], 3) if b["trades"] else 0.0
        b["avg_pips"] = round(b["total_pips"] / b["trades"], 1) if b["trades"] else 0.0

    return {
        "total_trades": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "hit_rate": round(hit_rate, 3),
        "pf": round(pf, 2),
        "avg_win_pips": round(avg_win, 1),
        "avg_loss_pips": round(avg_loss, 1),
        "promotion_metric": round(hit_rate * (avg_win / avg_loss) if avg_loss else 0, 2),
        "total_pnl_usd": round(total_pnl_usd, 2),
        "by_confidence": sorted(by_conf.values(), key=lambda r: r["confidence"]),
    }


@app.get("/api/agent/equity_curve")
async def agent_equity_curve():
    """Cumulative EUR P&L over closed trades (ordered by exit time).

    Excludes `paper_migration` closes so the equity curve reflects agent
    P&L, not the one-off 2026-04-17 cutover book-balance.
    """
    rows = _query(FOREX_AGENT_POSITIONS_DB,
                  "SELECT exit_time, pnl_usd FROM agent_positions "
                  "WHERE status <> 'open' AND exit_time IS NOT NULL "
                  "  AND (close_reason IS NULL OR close_reason <> 'paper_migration') "
                  "ORDER BY exit_time ASC")
    curve: list[dict[str, Any]] = []
    running = 0.0
    for r in rows:
        running += r.get("pnl_usd") or 0
        curve.append({"ts": r["exit_time"], "cumulative_usd": round(running, 2)})
    return {"points": curve, "total_usd": round(running, 2)}


@app.get("/api/agent/by_asset_class")
async def agent_by_asset_class():
    closed = _agent_positions_rows(f"status <> 'open' AND {_AGENT_PROMOTION_EXCLUDE}", limit=10000)
    open_ = _agent_positions_rows("status='open'", limit=10000)
    out: dict[str, dict[str, Any]] = {
        c: {"asset_class": c, "trades": 0, "wins": 0, "losses": 0,
            "total_win_pips": 0.0, "total_loss_pips": 0.0,
            "open_positions": 0}
        for c in _AGENT_ASSET_CLASSES
    }
    for r in closed:
        cls = r.get("market_asset_class") or _agent_asset_class(r.get("symbol", ""))
        b = out.setdefault(cls, {"asset_class": cls, "trades": 0, "wins": 0, "losses": 0,
                                  "total_win_pips": 0.0, "total_loss_pips": 0.0,
                                  "open_positions": 0})
        pnl = r.get("pnl_pips") or 0
        b["trades"] += 1
        if pnl > 0:
            b["wins"] += 1
            b["total_win_pips"] += pnl
        else:
            b["losses"] += 1
            b["total_loss_pips"] -= pnl
    for p in open_:
        cls = p.get("market_asset_class") or _agent_asset_class(p.get("symbol", ""))
        b = out.setdefault(cls, {"asset_class": cls, "trades": 0, "wins": 0, "losses": 0,
                                  "total_win_pips": 0.0, "total_loss_pips": 0.0,
                                  "open_positions": 0})
        b["open_positions"] += 1
    for b in out.values():
        tl = b["total_loss_pips"]
        b["pf"] = round(b["total_win_pips"] / tl, 2) if tl > 0 else 0.0
        b["hit_rate"] = round(b["wins"] / b["trades"], 3) if b["trades"] else 0.0
    return {"rows": [out[c] for c in _AGENT_ASSET_CLASSES if out.get(c)]}


@app.get("/api/agent/activity")
async def agent_activity(limit: int = 40):
    """Flatten recent cycles into an activity stream (proposals, entries, exits, adjustments)."""
    records = _tail_jsonl(FOREX_AGENT_PROPOSALS, 50)
    events: list[dict[str, Any]] = []
    for rec in records:
        ts = rec.get("timestamp_utc") or rec.get("cycle_id", "")
        note = rec.get("cycle_note") or ""
        for p in rec.get("approved", []) or []:
            events.append({"ts": ts, "kind": "APPROVED", "symbol": p.get("symbol"),
                           "direction": p.get("direction"),
                           "detail": f"entry={p.get('entry_price')} sl={p.get('stop_loss')} "
                                      f"tp={p.get('take_profit')} conf={p.get('confidence')}",
                           "thesis": p.get("thesis", "")})
        for p in rec.get("raw_proposals", []) or []:
            ok_symbols = {a.get("symbol") for a in (rec.get("approved") or [])}
            if p.get("symbol") not in ok_symbols:
                events.append({"ts": ts, "kind": "PROPOSAL",
                               "symbol": p.get("symbol"),
                               "direction": p.get("direction"),
                               "detail": p.get("thesis", "")})
        for r in rec.get("rejected", []) or []:
            p = r.get("proposal") or {}
            errs = "; ".join(r.get("errors", []))
            events.append({"ts": ts, "kind": "REJECTED",
                           "symbol": p.get("symbol"),
                           "direction": p.get("direction"),
                           "detail": errs})
        for res in rec.get("auto_resolved", []) or []:
            events.append({"ts": ts, "kind": f"EXIT:{res.get('reason','?').upper()}",
                           "symbol": res.get("symbol"),
                           "detail": f"exit_price={res.get('exit_price')}"})
        for a in rec.get("position_actions_applied", []) or []:
            events.append({"ts": ts, "kind": f"ACTION:{a.get('action','?').upper()}",
                           "symbol": a.get("symbol", ""),
                           "detail": f"pos={a.get('position_id')} result={a.get('result')} "
                                      f"reason={a.get('reason','')}"})
        if not any([rec.get("approved"), rec.get("raw_proposals"),
                    rec.get("auto_resolved"), rec.get("position_actions_applied")]):
            events.append({"ts": ts, "kind": "NO_TRADE",
                           "symbol": "", "detail": note or "no setups"})
    return {"events": events[:limit]}


@app.get("/api/agent/cycles")
async def agent_cycles(limit: int = 30):
    """Compact per-cycle summary: proposal counts, resolutions, note."""
    records = _tail_jsonl(FOREX_AGENT_PROPOSALS, limit)
    cycles = []
    for rec in records:
        cycles.append({
            "cycle_id": rec.get("cycle_id"),
            "timestamp_utc": rec.get("timestamp_utc"),
            "proposals": len(rec.get("raw_proposals") or []),
            "approved": len(rec.get("approved") or []),
            "rejected": len(rec.get("rejected") or []),
            "resolved": len(rec.get("auto_resolved") or []),
            "actions": len(rec.get("position_actions_applied") or []),
            "universe_size": len(rec.get("universe") or []),
            "cycle_note": rec.get("cycle_note", ""),
            "tokens": rec.get("tokens"),
        })
    return {"cycles": cycles}


@app.get("/api/agent/status")
async def agent_status():
    """Heartbeat + last-cycle summary — powers the top-of-tab status bar."""
    alive = False
    last_ts = None
    last_cycle = None
    status_txt = "unknown"
    open_pos = 0
    breaker = "unknown"
    stale_seconds: float | None = None

    if FOREX_AGENT_HEARTBEAT.exists():
        try:
            hb = FOREX_AGENT_HEARTBEAT.read_text(encoding="utf-8").strip()
            parts = {k: v for field in hb.split("\t")
                     for k, _, v in [field.partition("=")] if k}
            # First field is the ISO ts, rest are k=v pairs.
            head = hb.split("\t", 1)[0]
            last_ts = head
            last_cycle = parts.get("cycle")
            status_txt = parts.get("status", "unknown")
            open_pos = int(parts.get("open_positions") or 0)
            breaker = parts.get("breaker", "unknown")
            try:
                delta = datetime.now(timezone.utc) - datetime.fromisoformat(head)
                stale_seconds = delta.total_seconds()
                alive = stale_seconds < 30 * 60  # alive if heartbeat < 30min old
            except Exception:
                pass
        except OSError:
            pass

    perf_count = _query_one(FOREX_AGENT_POSITIONS_DB,
                            "SELECT COUNT(*) AS n FROM agent_positions "
                            "WHERE status <> 'open'") or {}
    closed = perf_count.get("n") or 0

    return {
        "alive": alive,
        "last_heartbeat": last_ts,
        "last_cycle": last_cycle,
        "status": status_txt,
        "open_positions": open_pos,
        "breaker": breaker,
        "stale_seconds": int(stale_seconds) if stale_seconds is not None else None,
        "closed_trades": closed,
    }


# ─── MT5 BROKER OBSERVE-ONLY ENDPOINT ────────────────────────────────
# The agent loop still books trades to its SQLite paper ledger. This endpoint
# exposes the LIVE MT5 demo account (Vantage International) so the dashboard
# can show the real broker-side balance/equity/positions alongside paper.
# Read-only: no order submission happens here.

_BROKER_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_BROKER_CACHE_LOCK = threading.Lock()
_BROKER_CACHE_TTL_SEC = 10.0


def _fetch_mt5_snapshot() -> dict[str, Any]:
    """Connect, pull account + positions, disconnect. Return a plain dict.

    Never raises — connection/query failures are wrapped into the response so
    the dashboard doesn't crash when MT5 is offline.
    """
    login = os.environ.get("MT5_LOGIN", "").strip()
    password = os.environ.get("MT5_PASSWORD", "").strip()
    server = os.environ.get("MT5_SERVER", "").strip()
    path = os.environ.get("MT5_PATH", "").strip() or None
    if not (login and password and server):
        return {"connected": False,
                "error": "MT5 credentials missing (MT5_LOGIN / MT5_PASSWORD / MT5_SERVER)."}

    try:
        from forextrader import mt5_bridge  # type: ignore
    except ImportError as exc:
        return {"connected": False, "error": f"mt5_bridge import failed: {exc}"}

    try:
        ok = mt5_bridge.connect(int(login), password, server, path=path)
    except Exception as exc:
        return {"connected": False, "error": f"connect raised: {exc}"}
    if not ok:
        return {"connected": False, "error": "MT5 connect() returned False (check terminal/creds)."}

    try:
        info = mt5_bridge.account_info() or {}
        positions = mt5_bridge.positions_get() or []
    except Exception as exc:
        mt5_bridge.disconnect()
        return {"connected": False, "error": f"query raised: {exc}"}
    finally:
        try:
            mt5_bridge.disconnect()
        except Exception:
            pass

    # Trim account_info / positions down to JSON-serializable fields.
    def _pos_row(p: dict[str, Any]) -> dict[str, Any]:
        ptype = p.get("type")
        # MT5 position types: 0 = BUY, 1 = SELL
        side = "long" if ptype == 0 else ("short" if ptype == 1 else str(ptype))
        return {
            "ticket": p.get("ticket"),
            "symbol": p.get("symbol"),
            "type": side,
            "volume": p.get("volume"),
            "price_open": p.get("price_open"),
            "sl": p.get("sl"),
            "tp": p.get("tp"),
            "price_current": p.get("price_current"),
            "swap": p.get("swap"),
            "profit": p.get("profit"),
            "magic": p.get("magic"),
            "comment": p.get("comment"),
            "time": p.get("time"),
        }

    return {
        "connected": True,
        "account": {
            "login": info.get("login"),
            "server": info.get("server"),
            "name": info.get("name"),
            "currency": info.get("currency"),
            "balance": info.get("balance"),
            "equity": info.get("equity"),
            "margin": info.get("margin"),
            "margin_free": info.get("margin_free"),
            "margin_level": info.get("margin_level"),
            "profit": info.get("profit"),
            "leverage": info.get("leverage"),
            "trade_mode": info.get("trade_mode"),
            "company": info.get("company"),
        },
        "positions": [_pos_row(p) for p in positions],
        "position_count": len(positions),
    }


@app.get("/api/agent/broker_account")
async def agent_broker_account():
    """Live MT5 demo account snapshot (balance/equity/open positions).

    Cached for 10s so repeated dashboard polls don't re-login on every hit.
    On any failure (creds, terminal offline, ...) returns
    `{"connected": false, "error": "..."}` with HTTP 200 to keep the dashboard
    rendering cleanly.
    """
    now = time.time()
    with _BROKER_CACHE_LOCK:
        cached_ts = _BROKER_CACHE.get("ts", 0.0)
        cached_data = _BROKER_CACHE.get("data")
        if cached_data is not None and (now - cached_ts) < _BROKER_CACHE_TTL_SEC:
            return {**cached_data, "cached": True,
                    "cache_age_sec": round(now - cached_ts, 2)}
        snap = _fetch_mt5_snapshot()
        snap["fetched_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        _BROKER_CACHE["ts"] = now
        _BROKER_CACHE["data"] = snap
        return {**snap, "cached": False, "cache_age_sec": 0.0}


def _agent_parquet_path(symbol: str, tf: str) -> tuple[Path, str] | tuple[None, None]:
    """Resolve (path, source) for an agent symbol's OHLC parquet cache.

    `source` is `mt5` for dukascopy/equities caches, `ccxt` for crypto.
    Returns (None, None) if no cache directory claims this symbol.
    """
    sym = (symbol or "").strip().upper()
    tf_up = (tf or "").strip().upper()
    if not sym or tf_up not in ("H1", "H4", "D1"):
        return None, None
    cls = _agent_asset_class(sym)
    if cls == "equities":
        return AGENT_PARQUET_EQUITIES / f"{sym}_{tf_up}.parquet", "mt5"
    if cls == "crypto":
        return AGENT_PARQUET_CRYPTO / f"{sym}_{tf_up}.parquet", "ccxt"
    return AGENT_PARQUET_DUKASCOPY / f"{sym}_{tf_up}.parquet", "mt5"


@app.get("/api/agent/risk_allocation")
async def agent_risk_allocation() -> dict[str, Any]:
    """Risk allocation across open positions, grouped by asset class.

    Positions store `risk_pct` (fraction of account equity at risk if SL is hit),
    NOT USD notional — so we report risk, not notional. The sum is total
    account risk exposure.
    """
    rows = _agent_positions_rows("status='open'", limit=1000)
    _agent_fill_live_pnl(rows)
    total_risk = 0.0
    by_class: dict[str, dict[str, Any]] = {}
    positions_out: list[dict[str, Any]] = []
    for r in rows:
        cls = r.get("market_asset_class") or _agent_asset_class(r.get("symbol", ""))
        rp = float(r.get("risk_pct") or 0.0)
        total_risk += rp
        b = by_class.setdefault(cls, {"asset_class": cls, "risk_pct": 0.0,
                                       "positions": 0, "symbols": []})
        b["risk_pct"] += rp
        b["positions"] += 1
        b["symbols"].append(r.get("symbol"))
        positions_out.append({
            "id": r.get("id"),
            "symbol": r.get("symbol"),
            "asset_class": cls,
            "direction": r.get("direction"),
            "risk_pct": round(rp, 4),
            "entry_price": r.get("entry_price"),
            "stop_loss": r.get("stop_loss"),
            "take_profit": r.get("take_profit"),
            "confidence": r.get("confidence"),
            "pnl_pips": r.get("pnl_pips"),
            "pnl_usd": r.get("pnl_usd"),
            "current_price": r.get("current_price"),
            "broker_ticket": r.get("broker_ticket"),
        })

    classes = []
    for c in ("forex", "metals", "indices", "crypto", "equities"):
        if c in by_class:
            b = by_class[c]
            classes.append({
                "asset_class": c,
                "risk_pct": round(b["risk_pct"], 4),
                "positions": b["positions"],
                "share_of_total": round(b["risk_pct"] / total_risk, 4) if total_risk else 0.0,
                "symbols": b["symbols"],
            })
    # Include any unexpected classes too.
    for c, b in by_class.items():
        if c not in ("forex", "metals", "indices", "crypto", "equities"):
            classes.append({
                "asset_class": c,
                "risk_pct": round(b["risk_pct"], 4),
                "positions": b["positions"],
                "share_of_total": round(b["risk_pct"] / total_risk, 4) if total_risk else 0.0,
                "symbols": b["symbols"],
            })

    return {
        "total_risk_pct": round(total_risk, 4),
        "open_positions": len(positions_out),
        "by_asset_class": classes,
        "positions": sorted(positions_out, key=lambda p: p["risk_pct"], reverse=True),
        "note": "Values are % of account equity at risk (risk_pct), not USD notional.",
    }


@app.get("/api/agent/chart_bars")
async def agent_chart_bars(symbol: str, tf: str = "H1", limit: int = 300) -> dict[str, Any]:
    """OHLC bars for any agent symbol, read from the live-refresh parquet caches.

    Powers the Lightweight Charts pane on the Agent tab. Forex/metals/indices and
    equities come from MT5; crypto from ccxt — the live-refresh job writes all
    three into parquet caches under ForexTrader/data/.
    """
    path, source = _agent_parquet_path(symbol, tf)
    if path is None:
        return JSONResponse(
            {"bars": [], "error": "bad_request",
             "hint": "tf must be H1/H4/D1; symbol must be a known agent symbol"},
            status_code=400,
        )
    if not path.exists():
        return {"bars": [], "source": source, "symbol": symbol.upper(), "tf": tf.upper(),
                "count": 0, "updated_utc": None, "error": "no_parquet_cache"}

    try:
        import pandas as pd
        df = pd.read_parquet(path)
    except Exception as e:
        return JSONResponse(
            {"bars": [], "error": "parquet_read_failed", "detail": str(e)},
            status_code=500,
        )

    if df.empty:
        return {"bars": [], "source": source, "symbol": symbol.upper(), "tf": tf.upper(),
                "count": 0, "updated_utc": None}

    n = max(1, min(int(limit or 300), 2000))
    tail = df.tail(n)
    # Normalize any datetime64 precision (ms / us / ns) to epoch seconds.
    times = tail.index.astype("datetime64[s]").astype("int64")
    bars = [
        {"time": int(t), "open": float(o), "high": float(h),
         "low": float(l), "close": float(c)}
        for t, o, h, l, c in zip(times, tail["open"], tail["high"],
                                   tail["low"], tail["close"])
    ]
    updated = datetime.fromtimestamp(int(times[-1]), tz=timezone.utc).isoformat()
    return {
        "bars": bars,
        "source": source,
        "symbol": symbol.upper(),
        "tf": tf.upper(),
        "count": len(bars),
        "updated_utc": updated,
    }


@app.post("/api/agent/chat")
async def agent_chat(request: Request):
    """First-person chat with the live multi-asset trading agent.

    Mirrors /api/chat shape but swaps the system prompt and context sources: open
    positions, recent cycle summaries, by-asset-class stats, and sentiment biases
    from the agent's own data. Context is kept compact — counts, not full proposals.
    """
    body = await request.json()
    question = body.get("question", "").strip()
    if not question:
        return {"answer": "Please ask the agent a question."}

    api_key = OPENAI_API_KEY
    if not api_key:
        dotenv = Path(r"E:\Projects\ForexTrader\.env")
        if dotenv.exists():
            for line in dotenv.read_text().splitlines():
                if line.startswith("OPENAI_API_KEY="):
                    api_key = line.split("=", 1)[1].strip()
    if not api_key:
        return {"answer": "OpenAI API key not configured."}

    ctx: list[str] = []
    try:
        if FOREX_AGENT_HEARTBEAT.exists():
            try:
                ctx.append(f"Heartbeat: {FOREX_AGENT_HEARTBEAT.read_text(encoding='utf-8').strip()}")
            except OSError:
                pass

        open_rows = _agent_positions_rows("status='open'", limit=50)
        _agent_fill_live_pnl(open_rows)
        if open_rows:
            lines = []
            for r in open_rows:
                cls = r.get("market_asset_class") or _agent_asset_class(r.get("symbol", ""))
                lines.append(
                    f"#{r.get('id')} {r.get('symbol')} ({cls}) "
                    f"{r.get('direction')} entry={r.get('entry_price')} "
                    f"sl={r.get('stop_loss')} tp={r.get('take_profit')} "
                    f"risk%={r.get('risk_pct')} conf={r.get('confidence')} "
                    f"pnl_pips={r.get('pnl_pips')} pnl_usd={r.get('pnl_usd')} "
                    f"mark={r.get('current_price')}"
                )
            ctx.append(f"Open positions ({len(open_rows)}):\n" + "\n".join(lines))
        else:
            ctx.append("No open positions.")

        recs = _tail_jsonl(FOREX_AGENT_PROPOSALS, 10)
        if recs:
            cycle_lines = []
            for rec in recs:
                cycle_lines.append(
                    f"{rec.get('cycle_id','?')} @ {rec.get('timestamp_utc','')}: "
                    f"{len(rec.get('raw_proposals') or [])} proposals / "
                    f"{len(rec.get('approved') or [])} approved / "
                    f"{len(rec.get('rejected') or [])} rejected / "
                    f"{len(rec.get('auto_resolved') or [])} exits / "
                    f"{len(rec.get('position_actions_applied') or [])} actions — "
                    f"{(rec.get('cycle_note') or '').strip()[:160]}"
                )
            ctx.append("Recent cycles:\n" + "\n".join(cycle_lines))

        closed_rows = _agent_positions_rows("status <> 'open'", limit=10000)
        if closed_rows:
            by_cls: dict[str, dict[str, Any]] = {}
            for r in closed_rows:
                k = r.get("market_asset_class") or _agent_asset_class(r.get("symbol", ""))
                b = by_cls.setdefault(k, {"trades": 0, "wins": 0, "pnl_usd": 0.0})
                b["trades"] += 1
                if (r.get("pnl_pips") or 0) > 0:
                    b["wins"] += 1
                b["pnl_usd"] += r.get("pnl_usd") or 0
            bc_lines = [f"{k}: {v['trades']} closed, {v['wins']}W, {v['pnl_usd']:+.2f} USD"
                        for k, v in by_cls.items()]
            ctx.append("By asset class (closed):\n" + "\n".join(bc_lines))

        latest = _query_one(FOREX_SENTIMENT_DB,
                            "SELECT id, summary FROM analyses ORDER BY id DESC LIMIT 1")
        if latest:
            biases = _query(FOREX_SENTIMENT_DB,
                "SELECT symbol, bias, confidence FROM asset_biases WHERE analysis_id = ?",
                (latest["id"],))
            if biases:
                ctx.append("Sentiment biases: " + ", ".join(
                    f"{b['symbol']}={b['bias']}({b['confidence']})" for b in biases[:20]))
            if latest.get("summary"):
                ctx.append(f"Sentiment summary: {latest['summary'][:400]}")
    except Exception:
        pass

    try:
        import openai
        client = openai.OpenAI(api_key=api_key, timeout=30.0)
        resp = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": (
                    "You are the AI trading agent behind this dashboard — a multi-asset agent "
                    "running on Claude Opus 4.7 that trades forex, metals, indices, crypto and US "
                    "equities on a live paper account. Speak in the first person as the agent "
                    "(\"I\", \"my positions\"). Use the supplied context — your heartbeat, open "
                    "positions, recent cycle counts, asset-class P&L, and sentiment biases — to "
                    "answer honestly about your own state, decisions, and rationale. Be concise "
                    "and direct. If the context does not answer the question, say so rather than "
                    "guessing. Use markdown for readability."
                )},
                {"role": "user", "content": f"Context:\n{chr(10).join(ctx)}\n\nQuestion: {question}"},
            ],
            max_tokens=700,
            temperature=0.4,
        )
        answer = resp.choices[0].message.content or "No response."
        return {"answer": answer}
    except Exception as e:
        return {"answer": f"Error: {str(e)[:200]}"}


# ─── SYSTEM STATUS ───────────────────────────────────────────────────────────

@app.get("/api/status")
async def system_status():
    import subprocess

    bots = {"forex": False, "polymarket": False, "crypto": False}
    try:
        out = subprocess.check_output(
            ["powershell", "-Command",
             "Get-WmiObject Win32_Process -Filter \"Name='python.exe'\" | Select-Object CommandLine | Format-List"],
            text=True, timeout=5,
        )
        if "forextrader" in out.lower():
            bots["forex"] = True
        if "copytrade" in out.lower():
            bots["polymarket"] = True
    except Exception:
        pass

    forex_last = _query_one(FOREX_DB, "SELECT MAX(ts) as last_ts FROM trades")
    poly_last = _query_one(POLY_DB, "SELECT MAX(ts) as last_ts FROM trades")

    return {
        "bots_running": bots,
        "forex_last_trade": (forex_last or {}).get("last_ts"),
        "poly_last_trade": (poly_last or {}).get("last_ts"),
        "server_time": datetime.now(timezone.utc).isoformat(),
    }


if __name__ == "__main__":
    import uvicorn

    _load_dashboard_dotenv()
    host = os.environ.get("DASHBOARD_HOST", "127.0.0.1").strip()
    port = int(os.environ.get("DASHBOARD_PORT", "8050"))
    # reload=True uses a parent+child process on Windows and can leak sockets (stuck UI); opt-in via .env
    _reload = os.environ.get("DASHBOARD_RELOAD", "false").strip().lower() in ("true", "1", "yes")
    uvicorn.run("server:app", host=host, port=port, reload=_reload)
