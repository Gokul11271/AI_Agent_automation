import sqlite3

conn = sqlite3.connect('data/trading_system.db')
c = conn.cursor()

print("--- ERROR LOGS (Order Rejections & Errors) ---")
rows = c.execute("SELECT id, component, message, timestamp FROM errors ORDER BY id DESC LIMIT 20;").fetchall()
for r in rows:
    print(r)

print("\n--- ERROR COUNT BY MESSAGE ---")
counts = c.execute("SELECT message, count(*) FROM errors GROUP BY message ORDER BY count(*) DESC LIMIT 10;").fetchall()
for r in counts:
    print(r)

conn.close()
