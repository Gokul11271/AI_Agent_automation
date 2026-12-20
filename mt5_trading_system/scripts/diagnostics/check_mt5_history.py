import MetaTrader5 as mt5
import datetime

if not mt5.initialize():
    print("MT5 initialization failed")
    exit()

acc = mt5.account_info()
print("=== ACCOUNT INFO ===")
print(f"Login: {acc.login}, Name: {acc.name}, Balance: {acc.balance}, Equity: {acc.equity}")

# Get all deals today
from_date = datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
to_date = datetime.datetime.now() + datetime.timedelta(days=1)
deals = mt5.history_deals_get(from_date, to_date)

print(f"\n=== DEALS TODAY ({len(deals) if deals else 0}) ===")
if deals:
    for d in deals:
        t_str = datetime.datetime.fromtimestamp(d.time).strftime('%H:%M:%S')
        action = "BUY" if d.type == mt5.DEAL_TYPE_BUY else "SELL"
        entry = "IN" if d.entry == mt5.DEAL_ENTRY_IN else ("OUT" if d.entry == mt5.DEAL_ENTRY_OUT else "IN/OUT")
        print(f"[{t_str}] Deal #{d.ticket} | Order #{d.order} | {d.symbol} | {action} {d.volume} @ {d.price} | Entry: {entry} | Profit: ${d.profit:.2f} | Magic: {d.magic} | Comment: {d.comment}")

# Check currently open positions
positions = mt5.positions_get()
print(f"\n=== CURRENT OPEN POSITIONS ({len(positions) if positions else 0}) ===")
if positions:
    for p in positions:
        pos_type = "BUY" if p.type == 0 else "SELL"
        print(f"Ticket #{p.ticket} | {p.symbol} | {pos_type} {p.volume} @ {p.price_open} | Current: {p.price_current} | SL: {p.sl} | TP: {p.tp} | Profit: ${p.profit:.2f} | Magic: {p.magic}")

mt5.shutdown()
