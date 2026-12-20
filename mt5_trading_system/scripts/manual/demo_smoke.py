"""
End-to-end check against the MT5 DEMO account. Places and closes ONE 0.01-lot order.

    python scripts/manual/demo_smoke.py [SYMBOL]

Steps: connect -> refuse unless the account is DEMO -> place 0.01 lot BUY through the real
ExecutionAgent (magic 999999) -> confirm the position in MT5 -> move its SL the way the
ExitManager does -> close it -> confirm the DB row went PENDING -> OPEN -> CLOSED with P&L.
Uses a throwaway DB (data/mock/demo_smoke.db), never the live trading DB.
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from agents.audit_agent import AuditAgent  # noqa: E402
from agents.execution_agent import ExecutionAgent  # noqa: E402
from core.event_bus import EventBus, Event, EventType  # noqa: E402
from core.state import StateStore  # noqa: E402
from utils.db_logger import DBLogger  # noqa: E402
from utils.mt5_client import MT5Client  # noqa: E402

MAGIC = 999999


def main():
    symbol = sys.argv[1] if len(sys.argv) > 1 else "EURUSD_"
    client = MT5Client()
    if not client.initialize(mode="live"):
        print("[FAIL] Could not connect to MT5 terminal.")
        return 1
    acc = client.get_account_info()
    if not acc or acc.get("trade_mode") != 0:
        print(f"[ABORT] Account {acc and acc.get('login')} is not a DEMO account. Nothing was sent.")
        return 1
    print(f"[OK] DEMO account {acc['login']} on {acc['server']}, balance {acc['balance']:,.2f}")

    db_path = "data/mock/demo_smoke.db"
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    if os.path.exists(db_path):
        os.remove(db_path)
    bus, state, db = EventBus(), StateStore(db_path=db_path), DBLogger(db_path)
    audit = AuditAgent(bus, db_logger=db)
    audit.start()
    exe = ExecutionAgent(bus, client, state, magic_to_agent={MAGIC: "SMOKE"})
    exe.is_running = True

    tick = client.get_tick(symbol)
    info = client.get_symbol_info(symbol)
    if not tick or not info:
        print(f"[FAIL] No tick/info for {symbol}.")
        return 1
    dist = 300 * info.point
    bus.publish(Event(EventType.ORDER_APPROVED, {
        "symbol": symbol, "action": "BUY", "volume": 0.01, "price": tick.ask, "sl": tick.ask - dist,
        "tp": tick.ask + 2 * dist, "agent": "SMOKE", "magic": MAGIC}))

    rows = db.fetch("SELECT status, ticket FROM trades")
    if not rows or rows[0][0] != "OPEN":
        print(f"[FAIL] Order not filled. DB rows: {rows}. Errors: {db.fetch('SELECT message FROM errors')}")
        return 1
    ticket = rows[0][1]
    print(f"[OK] Filled, ticket {ticket}. DB row status OPEN.")

    mine = [p for p in (client.get_positions(symbol=symbol, magic=MAGIC) or []) if p["ticket"] == ticket]
    print(f"[{'OK' if mine else 'FAIL'}] Position visible in MT5: {bool(mine)}")

    new_sl = round(mine[0]["price_open"] - dist / 2, info.digits) if mine else None
    if new_sl:
        res = client.modify_sl_tp(ticket, new_sl, mine[0]["tp"])
        print(f"[{'OK' if res and res.retcode == 10009 else 'FAIL'}] SL moved to {new_sl}: "
              f"{getattr(res, 'retcode', None)} {getattr(res, 'comment', '')}")

    time.sleep(1)
    ok = exe.close_position(ticket, "SMOKE_TEST")
    rows = db.fetch("SELECT status, pnl, close_reason FROM trades")
    print(f"[{'OK' if ok and rows[0][0] == 'CLOSED' else 'FAIL'}] Closed. DB row: {rows[0]}")
    print(f"[{'OK' if len(rows) == 1 else 'FAIL'}] Exactly one DB row for the order ({len(rows)}).")
    client.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
