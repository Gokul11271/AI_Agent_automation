import os
import threading
import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
import json
import asyncio
import sqlite3
import time
from core.event_bus import Event, EventType
from core.state import MarketRegime

# Optional MT5 client reference for periodic balance refresh
mt5_client_ref = None

app = FastAPI()

# Shared references
event_bus_ref = None
state_store_ref = None
db_path_ref = "data/trading_system.db"
system_active = True
active_sockets = []
_last_balance_refresh = 0.0

class TradeRequest(BaseModel):
    symbol: str
    action: str  # BUY or SELL
    volume: float

class ToggleRequest(BaseModel):
    active: bool

# Serve static dashboard files
static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
if os.path.exists(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

@app.get("/")
async def get_index():
    index_path = os.path.join(static_dir, "index.html")
    if os.path.exists(index_path):
        with open(index_path, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read(), status_code=200)
    return HTMLResponse(content="<h1>Dashboard index.html not found</h1>", status_code=404)

@app.post("/api/trade")
async def place_trade(req: TradeRequest):
    global event_bus_ref, state_store_ref
    if not event_bus_ref or not state_store_ref:
        return {"status": "error", "message": "Trading system not connected"}
    
    state = state_store_ref.get_market_state(req.symbol)
    price = state.current_price if state else 1.1000
    atr = state.atr if state else 0.0005
    spread = state.spread if state else 0.0001
    
    # Standard manual exits calculations
    sl = price - 1.5 * atr if req.action.upper() == 'BUY' else price + 1.5 * atr
    tp = price + 3.0 * atr if req.action.upper() == 'BUY' else price - 3.0 * atr
    
    intent = {
        "symbol": req.symbol,
        "action": req.action.upper(),
        "volume": req.volume,
        "price": price,
        "sl": sl,
        "tp": tp,
        "spread": spread,
        "atr": atr,
        "is_manual": True,
        "price_time": time.time()
    }
    
    event_bus_ref.publish(Event(EventType.TRADE_INTENT, intent))
    return {"status": "success", "message": f"Manual {req.action} intent published for {req.symbol}", "intent": intent}

@app.post("/api/toggle")
async def toggle_system(req: ToggleRequest):
    global system_active
    system_active = req.active
    return {"status": "success", "active": system_active}

@app.get("/api/trades")
async def get_recent_trades():
    global db_path_ref
    if not os.path.exists(db_path_ref):
        return []
    try:
        conn = sqlite3.connect(db_path_ref)
        cursor = conn.cursor()
        cursor.execute("SELECT id, symbol, action, volume, price, sl, tp, pnl, status, timestamp FROM trades ORDER BY id DESC LIMIT 20")
        rows = cursor.fetchall()
        conn.close()
        trades = []
        for r in rows:
            trades.append({
                "id": r[0],
                "symbol": r[1],
                "action": r[2],
                "volume": r[3],
                "price": r[4],
                "sl": r[5],
                "tp": r[6],
                "pnl": r[7],
                "status": r[8],
                "timestamp": r[9]
            })
        return trades
    except Exception as e:
        return {"status": "error", "message": str(e)}

@app.get("/api/state")
@app.get("/api/metrics")
async def get_metrics():
    return get_system_state_snapshot()

@app.get("/api/logs")
async def get_recent_logs():
    global db_path_ref
    if not os.path.exists(db_path_ref):
        return []
    try:
        conn = sqlite3.connect(db_path_ref)
        cursor = conn.cursor()
        cursor.execute("SELECT id, timestamp, component, message FROM errors ORDER BY id DESC LIMIT 20")
        rows = cursor.fetchall()
        conn.close()
        logs = []
        for r in rows:
            logs.append({
                "id": r[0],
                "timestamp": r[1],
                "component": r[2],
                "message": r[3]
            })
        return logs
    except Exception as e:
        return {"status": "error", "message": str(e)}

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    active_sockets.append(websocket)
    try:
        while True:
            state_data = get_system_state_snapshot()
            await websocket.send_json(state_data)
            await asyncio.sleep(1.0)
    except WebSocketDisconnect:
        active_sockets.remove(websocket)

def _refresh_balance_from_mt5():
    """Periodically pull the latest account balance from MT5 to keep state_store in sync."""
    global mt5_client_ref, state_store_ref, _last_balance_refresh
    now = time.time()
    if mt5_client_ref and state_store_ref and (now - _last_balance_refresh) > 5.0:
        try:
            if not getattr(mt5_client_ref, 'mock_mode', True):
                acc = mt5_client_ref.get_account_info()
                if acc and 'balance' in acc:
                    state_store_ref.balance = float(acc['balance'])
                    _last_balance_refresh = now
        except Exception:
            pass

def get_system_state_snapshot():
    global state_store_ref, system_active

    # Periodically refresh live balance from MT5
    _refresh_balance_from_mt5()

    if not state_store_ref:
        return {
            "status": "DISCONNECTED",
            "active_regime": "None",
            "active_strategy": "None",
            "balance": 10000.0,
            "daily_pnl": 0.0,
            "consecutive_losses": 0,
            "session": "--",
            "symbols": {}
        }

    balance = getattr(state_store_ref, 'balance', 10000.0)
    daily_start = getattr(state_store_ref, 'daily_start_balance', balance) or balance

    # Determine current session from most recently updated symbol state
    session = "--"
    regime = state_store_ref.active_regime
    if state_store_ref.market_states:
        # Pick the most recently updated symbol's session
        latest_state = max(state_store_ref.market_states.values(), key=lambda s: s.timestamp)
        session = latest_state.session
        # Always use the most recent symbol's regime for display
        regime = latest_state.regime
        state_store_ref.active_regime = regime

    # Recovery baseline and target calculation
    baseline = 100000.0
    try:
        if os.path.exists(db_path_ref):
            conn = sqlite3.connect(db_path_ref)
            cur = conn.cursor()
            cur.execute("SELECT baseline FROM recovery_baseline WHERE id = 1")
            row = cur.fetchone()
            if row:
                baseline = float(row[0])
            conn.close()
    except Exception:
        pass

    recovery_target = max(0.0, baseline - balance)
    recovery_progress = min(100.0, (balance / baseline) * 100.0) if baseline > 0 else 100.0

    snapshot = {
        "status": "RUNNING" if system_active else "PAUSED",
        "active_regime": regime.name if regime else "SIDEWAYS",
        "balance": balance,
        "daily_start_balance": daily_start,
        "daily_pnl": state_store_ref.daily_pnl,
        "consecutive_losses": state_store_ref.consecutive_losses,
        "session": session,
        "baseline": baseline,
        "recovery_target": round(recovery_target, 2),
        "recovery_progress_pct": round(recovery_progress, 2),
        "commission_rate_rt": 32.20,
        "symbols": {}
    }

    for symbol, state in state_store_ref.market_states.items():
        snapshot["symbols"][symbol] = {
            "price": state.current_price,
            "spread": state.spread,
            "atr": state.atr,
            "rsi": state.rsi,
            "adx": state.adx,
            "ema20": state.ema_20,
            "ema50": state.ema_50,
            "ema200": state.ema_200,
            "bb_middle": state.bb_middle,
            "bb_upper": state.bb_upper,
            "bb_lower": state.bb_lower,
            "macd": state.macd,
            "session": state.session,
            "is_consolidating": state.is_consolidating
        }
    return snapshot

def run_server(host="127.0.0.1", port=5000):
    uvicorn.run(app, host=host, port=port, log_level="warning")

def start_dashboard(event_bus, state_store, db_path, port=5000, mt5_client=None):
    global event_bus_ref, state_store_ref, db_path_ref, mt5_client_ref
    event_bus_ref = event_bus
    state_store_ref = state_store
    db_path_ref = db_path
    mt5_client_ref = mt5_client

    thread = threading.Thread(target=run_server, kwargs={"port": port}, daemon=True)
    thread.start()
    return thread
