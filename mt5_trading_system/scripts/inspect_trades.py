import sqlite3

conn = sqlite3.connect('data/trading_system.db')
c = conn.cursor()

print("--- OPEN/FILLED TRADES IN DB ---")
rows = c.execute("SELECT id, symbol, action, volume, price, sl, tp, pnl, status FROM trades WHERE status IN ('OPEN', 'FILLED');").fetchall()
for r in rows:
    print(r)

print("\n--- ALL TRADES IN DB (TOP 20) ---")
rows = c.execute("SELECT id, symbol, action, volume, price, sl, tp, pnl, status FROM trades ORDER BY id DESC LIMIT 20;").fetchall()
for r in rows:
    print(r)

conn.close()
