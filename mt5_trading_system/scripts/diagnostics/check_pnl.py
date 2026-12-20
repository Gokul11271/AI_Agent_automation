import sqlite3
import datetime

conn = sqlite3.connect('data/trading_system.db')
c = conn.cursor()

sod = int(datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())

# Per-symbol breakdown
print("=== Per-Symbol Performance Today ===")
rows = c.execute(
    "SELECT symbol, pnl FROM trades WHERE status='CLOSED' AND timestamp>=?",
    (sod,)
).fetchall()

sym_data = {}
for r in rows:
    sym = r[0]
    pnl = r[1] or 0.0
    if sym not in sym_data:
        sym_data[sym] = {"total": 0, "wins": 0, "losses": 0, "best": 0, "worst": 0}
    sym_data[sym]["total"] += pnl
    if pnl > 0:
        sym_data[sym]["wins"] += 1
        sym_data[sym]["best"] = max(sym_data[sym]["best"], pnl)
    else:
        sym_data[sym]["losses"] += 1
        sym_data[sym]["worst"] = min(sym_data[sym]["worst"], pnl)

for sym, d in sorted(sym_data.items(), key=lambda x: x[1]["total"]):
    total_trades = d["wins"] + d["losses"]
    wr = d["wins"] / total_trades * 100 if total_trades > 0 else 0
    print(f"  {sym:12s}: Net=${d['total']:+.2f}  W:{d['wins']} L:{d['losses']}  WR:{wr:.0f}%  Best=+${d['best']:.2f}  Worst=${d['worst']:.2f}")

# Biggest losers
print("\n=== Worst Individual Trades ===")
worst = c.execute(
    "SELECT symbol, action, volume, price, pnl, timestamp FROM trades WHERE status='CLOSED' AND timestamp>=? ORDER BY pnl ASC LIMIT 8",
    (sod,)
).fetchall()
for r in worst:
    ts = datetime.datetime.fromtimestamp(r[5]).strftime('%H:%M')
    print(f"  [{ts}] {r[0]} {r[1]} {r[2]:.2f}L @ {r[3]:.3f} => ${r[4]:.2f}")

# Show commission drag estimate
print("\n=== Commission Analysis ===")
total_trades = c.execute("SELECT COUNT(*) FROM trades WHERE status='CLOSED' AND timestamp>=?", (sod,)).fetchone()[0]
total_vol = c.execute("SELECT SUM(volume) FROM trades WHERE status='CLOSED' AND timestamp>=?", (sod,)).fetchone()[0] or 0
est_commission = total_vol * 32.20
gross_pnl_row = c.execute("SELECT SUM(pnl) FROM trades WHERE status='CLOSED' AND timestamp>=?", (sod,)).fetchone()[0] or 0
print(f"  Total trades: {total_trades}")
print(f"  Total volume: {total_vol:.2f} lots")
print(f"  Net realized PnL (already includes commissions): ${gross_pnl_row:.2f}")
print(f"  Balance: $99176.85 | Start: $99965.60 | Day PnL: ${99176.85 - 99965.60:.2f}")

conn.close()
