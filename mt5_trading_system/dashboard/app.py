"""
Private web control panel (FastAPI).

Binds to 127.0.0.1 only. To reach it from the internet, run a Cloudflare Tunnel
(deploy/tunnel.md) - never port-forward it directly.
"""
import asyncio
import datetime as dt
import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass, field

import uvicorn
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from core.control import RUNNING, PAUSED, STOPPED
from dashboard.auth import PanelAuth, SESSION_COOKIE, SESSION_TTL_SEC, CSRF_HEADER, client_ip

logger = logging.getLogger("mt5_agent_system.dashboard")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
PUBLIC_PATHS = {"/login", "/api/login", "/healthz"}


@dataclass
class PanelContext:
    state_store: object
    control: object
    executor: object
    mt5_client: object
    market_hours: object
    db_path: str
    traders: dict = field(default_factory=dict)      # name -> trader
    risk_agent: object = None
    started_at: float = field(default_factory=time.time)


class LoginRequest(BaseModel):
    password: str


def create_app(ctx: PanelContext, auth: PanelAuth) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    # ------------------------------------------------------------------ middleware
    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if not (path in PUBLIC_PATHS or path.startswith("/static/")):
            if not auth.valid(request.cookies.get(SESSION_COOKIE)):
                if path.startswith("/api/"):
                    return JSONResponse({"detail": "Not logged in"}, status_code=401)
                return RedirectResponse("/login", status_code=303)
        if request.method == "POST" and request.headers.get(CSRF_HEADER) != "1":
            return JSONResponse({"detail": "Missing request header"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self' ws: wss:; "
            "img-src 'self' data:; frame-ancestors 'none'")
        return response

    # ------------------------------------------------------------------ pages
    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/login")
    async def login_page():
        return FileResponse(os.path.join(STATIC_DIR, "login.html"))

    @app.get("/")
    async def index():
        return FileResponse(os.path.join(STATIC_DIR, "index.html"))

    # ------------------------------------------------------------------ auth api
    @app.post("/api/login")
    async def login(req: LoginRequest, request: Request):
        ip = client_ip(request)
        if not auth.enabled:
            return JSONResponse({"detail": "Panel password not configured (set PANEL_PASSWORD in config/panel.env)."},
                                status_code=503)
        if auth.locked_out(ip):
            return JSONResponse({"detail": "Too many failed attempts. Try again in 15 minutes."}, status_code=429)
        if not auth.check_password(ip, req.password):
            await asyncio.sleep(1.0)
            logger.warning(f"Failed panel login from {ip}")
            return JSONResponse({"detail": "Wrong password."}, status_code=401)
        logger.info(f"Panel login from {ip}")
        resp = JSONResponse({"ok": True})
        secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
        resp.set_cookie(SESSION_COOKIE, auth.issue(), max_age=SESSION_TTL_SEC, httponly=True,
                        samesite="strict", secure=secure)
        return resp

    @app.post("/api/logout")
    async def logout():
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(SESSION_COOKIE)
        return resp

    # ------------------------------------------------------------------ data api
    @app.get("/api/overview")
    async def overview():
        return build_overview(ctx)

    @app.get("/api/positions")
    async def positions():
        return sorted(ctx.state_store.positions_snapshot(), key=lambda p: p.get("opened_at", 0), reverse=True)

    @app.get("/api/trades")
    async def trades(limit: int = 50):
        return recent_trades(ctx.db_path, min(max(limit, 1), 500))

    @app.get("/api/logs")
    async def logs():
        rows = _query(ctx.db_path, "SELECT timestamp, component, message FROM errors ORDER BY id DESC LIMIT 30")
        return [{"timestamp": r[0], "component": r[1], "message": r[2]} for r in rows]

    # ------------------------------------------------------------------ control api
    @app.post("/api/agents/{name}/{action}")
    async def agent_action(name: str, action: str):
        name = name.upper()
        if name not in ctx.control.agents():
            return JSONResponse({"detail": f"Unknown agent {name}"}, status_code=404)
        target = {"start": RUNNING, "pause": PAUSED, "stop": STOPPED}.get(action)
        if not target:
            return JSONResponse({"detail": "Action must be start, pause or stop"}, status_code=400)
        ctx.control.set_state(name, target, source="panel")
        closed = 0
        if target == STOPPED:
            closed = await asyncio.to_thread(ctx.executor.close_agent_positions, name, "PANEL_STOP")
        return {"ok": True, "agent": name, "state": target, "closed_positions": closed}

    @app.post("/api/positions/{ticket}/close")
    async def close_position(ticket: int):
        ok = await asyncio.to_thread(ctx.executor.close_position, ticket, "PANEL_CLOSE")
        return {"ok": ok}

    @app.post("/api/kill")
    async def kill_all():
        for a in ctx.control.agents():
            ctx.control.set_state(a, STOPPED, source="panel kill-switch")
        closed = await asyncio.to_thread(ctx.executor.close_all, "PANEL_KILL")
        return {"ok": True, "closed_positions": closed}

    @app.post("/api/reset_circuit_breaker")
    async def reset_breaker():
        ctx.state_store.reset_circuit_breaker()
        if ctx.risk_agent is not None:
            ctx.risk_agent.reset_counters()
        return {"ok": True}

    # ------------------------------------------------------------------ live push
    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        if not auth.valid(websocket.cookies.get(SESSION_COOKIE)):
            await websocket.close(code=4401)
            return
        await websocket.accept()
        try:
            while True:
                await websocket.send_json({"overview": build_overview(ctx),
                                           "positions": ctx.state_store.positions_snapshot()})
                await asyncio.sleep(1.0)
        except (WebSocketDisconnect, RuntimeError):
            pass

    return app


# ---------------------------------------------------------------------- read models
def _query(db_path, sql, params=()):
    if not os.path.exists(db_path):
        return []
    try:
        with sqlite3.connect(db_path, timeout=5) as conn:
            return conn.execute(sql, params).fetchall()
    except Exception as e:
        logger.error(f"panel query failed: {e}")
        return []


def _day_start() -> float:
    now = dt.datetime.now(tz=dt.timezone.utc)
    return dt.datetime(now.year, now.month, now.day, tzinfo=dt.timezone.utc).timestamp()


def agent_stats(db_path, agent):
    today = _query(db_path, "SELECT COUNT(*), COALESCE(SUM(pnl),0), COALESCE(SUM(pnl>0),0) FROM trades "
                            "WHERE status='CLOSED' AND agent=? AND close_time>=?", (agent, _day_start()))
    month = _query(db_path, "SELECT COUNT(*), COALESCE(SUM(pnl),0), COALESCE(SUM(pnl>0),0), "
                            "COALESCE(AVG(CASE WHEN pnl>0 THEN pnl END),0), COALESCE(AVG(CASE WHEN pnl<=0 THEN pnl END),0) "
                            "FROM trades WHERE status='CLOSED' AND agent=? AND close_time>=?",
                   (agent, time.time() - 30 * 86400))
    t, m = (today[0] if today else (0, 0, 0)), (month[0] if month else (0, 0, 0, 0, 0))
    return {
        "closed_today": t[0], "pnl_today": round(t[1], 2),
        "closed_30d": m[0], "pnl_30d": round(m[1], 2), "win_rate_30d": round(100.0 * m[2] / m[0], 1) if m[0] else None,
        "avg_win_30d": round(m[3], 2), "avg_loss_30d": round(m[4], 2),
    }


def build_overview(ctx: PanelContext) -> dict:
    s = ctx.state_store
    mh = ctx.market_hours
    agents = {}
    for name, info in ctx.control.snapshot().items():
        trader = ctx.traders.get(name)
        entry = {
            "state": info["state"],
            "open_positions": sum(1 for p in s.positions_snapshot() if p.get("agent") == name),
            "trades_today": s.trades_today.get(name, 0),
            "floating_pnl": round(sum(p.get("pnl", 0.0) for p in s.positions_snapshot() if p.get("agent") == name), 2),
            "risk_pct": getattr(trader, "risk_pct", None),
            "magic": getattr(trader, "magic", None),
        }
        entry.update(agent_stats(ctx.db_path, name))
        if hasattr(trader, "last_scan"):
            entry["last_scan"] = trader.last_scan
        agents[name] = entry
    regimes = {sym: st.regime.name for sym, st in s.market_states.items()}
    return {
        "server_time": time.time(),
        "uptime_sec": int(time.time() - ctx.started_at),
        "mode": getattr(ctx.mt5_client, "mode", "?"),
        "connected": bool(ctx.mt5_client.is_ready()) if ctx.mt5_client else False,
        "market": mh.status() if mh else "UNKNOWN",
        "balance": round(s.balance, 2),
        "equity": round(getattr(s, "equity", s.balance), 2),
        "day_start_balance": round(s.daily_start_balance, 2),
        "realized_today": round(s.daily_pnl, 2),
        "floating": round(s.get_floating_pnl(), 2),
        "daily_loss_pct": round(s.get_daily_loss_pct(), 2),
        "daily_lockout": s.daily_loss_lockout,
        "consecutive_losses": s.consecutive_losses,
        "agents": agents,
        "regimes": regimes,
    }


def recent_trades(db_path, limit):
    rows = _query(db_path, "SELECT id, agent, symbol, action, volume, price, close_price, sl, tp, pnl, status, "
                           "close_reason, timestamp, close_time, ticket FROM trades "
                           "WHERE status IN ('OPEN','CLOSED') ORDER BY id DESC LIMIT ?", (limit,))
    keys = ["id", "agent", "symbol", "action", "volume", "price", "close_price", "sl", "tp", "pnl", "status",
            "close_reason", "timestamp", "close_time", "ticket"]
    return [dict(zip(keys, r)) for r in rows]


def start_dashboard(ctx: PanelContext, auth: PanelAuth, host="127.0.0.1", port=5000):
    app = create_app(ctx, auth)
    if not auth.enabled:
        logger.critical("PANEL_PASSWORD is not set - the panel will refuse all logins. "
                        "Copy config/panel.env.example to config/panel.env and set a password.")
    config = uvicorn.Config(app, host=host, port=port, log_level="warning", proxy_headers=True,
                            forwarded_allow_ips="127.0.0.1")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True, name="panel")
    thread.start()
    logger.info(f"Control panel listening on http://{host}:{port}")
    return server
