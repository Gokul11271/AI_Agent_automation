import sqlite3
import datetime

conn = sqlite3.connect('data/trading_system.db')
c = conn.cursor()
sod = int(datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())

print("=" * 60)
print("      WHY ARE WE LOSING MONEY?  (Full Breakdown)")
print("=" * 60)

rows = c.execute(
    "SELECT symbol, action, volume, price, pnl, timestamp FROM trades WHERE status='CLOSED' AND timestamp>=? ORDER BY timestamp",
    (sod,)
).fetchall()

# Separate wins vs losses
wins = [r for r in rows if (r[4] or 0) > 0]
losses = [r for r in rows if (r[4] or 0) <= 0]

total_win_pnl   = sum(r[4] for r in wins)
total_loss_pnl  = sum(r[4] for r in losses)
avg_win         = total_win_pnl / len(wins) if wins else 0
avg_loss        = total_loss_pnl / len(losses) if losses else 0

print(f"\n  Total trades today : {len(rows)}")
print(f"  Wins               : {len(wins)}  (avg +${avg_win:.2f} each)")
print(f"  Losses             : {len(losses)}  (avg  ${avg_loss:.2f} each)")
print(f"  Total win $        : +${total_win_pnl:.2f}")
print(f"  Total loss $       :  ${total_loss_pnl:.2f}")
print(f"  NET                :  ${total_win_pnl+total_loss_pnl:.2f}")

print("\n--- PROBLEM 1: Average loss > average win ---")
if abs(avg_loss) > avg_win:
    ratio = abs(avg_loss) / avg_win if avg_win > 0 else 999
    print(f"  Each loss (${abs(avg_loss):.2f}) is {ratio:.1f}x bigger than each win (${avg_win:.2f})")
    print(f"  Even with 70% win rate, you STILL lose overall.")
    needed_wr = abs(avg_loss) / (avg_win + abs(avg_loss)) * 100
    print(f"  To break even you need WIN RATE >= {needed_wr:.0f}% (you have {len(wins)/len(rows)*100:.0f}%)")

print("\n--- PROBLEM 2: XAGUSD (Silver) catastrophe ---")
ag_losses = [r for r in rows if 'XAG' in r[0] and (r[4] or 0) < 0]
ag_wins   = [r for r in rows if 'XAG' in r[0] and (r[4] or 0) > 0]
ag_total  = sum(r[4] for r in rows if 'XAG' in r[0])
print(f"  Silver trades: {len(ag_wins)} wins / {len(ag_losses)} losses  Net: ${ag_total:.2f}")
print(f"  Silver alone caused {abs(ag_total)/abs(total_win_pnl+total_loss_pnl)*100:.0f}% of all losses!")
print(f"  -> Silver DISABLED in settings.yaml (restart needed)")

print("\n--- PROBLEM 3: Commission drag ---")
total_vol = sum(r[2] for r in rows)
commission_est = total_vol * 32.20
print(f"  Total volume traded: {total_vol:.2f} lots")
print(f"  Estimated commissions paid: ~${commission_est:.2f}")
print(f"  That's ${commission_est/len(rows):.2f} per trade eaten before you even move")

print("\n--- PROBLEM 4: Pre-fix 0.50 lot trades (early morning) ---")
big_lot = [r for r in rows if r[2] >= 0.50]
big_loss = sum(r[4] for r in big_lot if (r[4] or 0) < 0)
print(f"  Trades at 0.50 lots: {len(big_lot)}")
for r in big_lot:
    ts = datetime.datetime.fromtimestamp(r[5]).strftime('%H:%M')
    print(f"    [{ts}] {r[0]} {r[1]} {r[2]:.2f}L => ${r[4]:.2f}")
print(f"  Pre-fix large-lot losses total: ${big_loss:.2f}")
print(f"  -> Volume now capped at 0.10 lots max")

print("\n--- WHAT FOREX PAIRS DID TODAY ---")
fx = [r for r in rows if 'XAU' not in r[0] and 'XAG' not in r[0] and 'XTI' not in r[0] and 'BTC' not in r[0]]
print(f"  Forex trades executed: {len(fx)}  (they were all rejected by CostFilter)")
print(f"  -> min_rr_after_cost lowered from 1.0 to 0.90 (restart needed)")

print("\n--- SUMMARY OF FIXES APPLIED ---")
print("  1. Silver (XAGUSD_) DISABLED in symbols list")
print("  2. Profit targets RAISED: Range $12->$20, Trend $20->$35")
print("  3. CostFilter threshold LOWERED 1.0->0.90 (Forex can now trade)")
print("  4. Basket hard stop TIGHTENED: $120->$45 (cuts losers faster)")
print("  5. Adverse drawdown freeze TIGHTENED: $35->$20")
print()
print("  *** PLEASE RESTART bot to apply all fixes ***")

conn.close()
