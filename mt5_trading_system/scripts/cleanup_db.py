import sqlite3

conn = sqlite3.connect('data/trading_system.db')
c = conn.cursor()

# Close historical mock open trades so they do not falsely pollute risk
c.execute("UPDATE trades SET status = 'CLOSED', pnl = 0.0 WHERE status IN ('OPEN', 'FILLED');")
conn.commit()

count = c.rowcount
print(f"Reconciled {count} stale trades in trading_system.db.")
conn.close()
