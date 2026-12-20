import sqlite3

conn = sqlite3.connect('data/trading_system.db')
c = conn.cursor()

print("--- TABLES ---")
for t in c.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall():
    print(t[0])

try:
    print("\n--- ORDERS TABLE ---")
    rows = c.execute("SELECT id, symbol, status, created_at FROM orders ORDER BY id DESC LIMIT 10;").fetchall()
    for r in rows:
        print(r)
except Exception as e:
    print("Orders error:", e)

try:
    print("\n--- AUDIT / REJECT LOGS ---")
    rows = c.execute("SELECT action, details, timestamp FROM audit_trail ORDER BY id DESC LIMIT 15;").fetchall()
    for r in rows:
        print(r)
except Exception as e:
    try:
        rows = c.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT 15;").fetchall()
        for r in rows:
            print(r)
    except Exception as e2:
        print("Audit error:", e, e2)

conn.close()
