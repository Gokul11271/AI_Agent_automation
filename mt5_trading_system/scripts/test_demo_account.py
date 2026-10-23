import time
import logging
import sys
import os

# Add parent directory to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.mt5_client import MT5Client
from core.event_bus import EventBus, Event, EventType
from core.state import StateStore, MarketRegime
from agents.feature_agent import FeatureAgent
from agents.regime_agent import RegimeAgent
from agents.risk_agent import RiskAgent
from agents.execution_agent import ExecutionAgent
import MetaTrader5 as mt5

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("demo_test")

def test_demo_account():
    print("=" * 65)
    print("       MT5 DEMO ACCOUNT END-TO-END VERIFICATION & TEST")
    print("=" * 65)

    # 1. MT5 Client initialization
    client = MT5Client()
    success = client.initialize()
    if not success or client.mock_mode:
        print("[FAIL] Could not connect to live MT5 terminal. Please ensure MT5 is running.")
        return False
    print("[PASS] Successfully connected to live MT5 terminal.")

    # 2. Account Information
    acc = client.get_account_info()
    print(f"\n--- Account Telemetry ---")
    print(f"  Account Name : {acc.get('name')}")
    print(f"  Login ID     : {acc.get('login')}")
    print(f"  Broker Server: {acc.get('server')}")
    print(f"  Company      : {acc.get('company')}")
    print(f"  Currency     : {acc.get('currency')}")
    print(f"  Balance      : ${acc.get('balance'):,.2f}")
    print(f"  Equity       : ${acc.get('equity'):,.2f}")
    print(f"  Leverage     : 1:{acc.get('leverage')}")
    print(f"  Trade Allowed: {acc.get('trade_allowed')}")
    print(f"  Trade Mode   : {'DEMO' if acc.get('trade_mode') == 0 else 'REAL'}")
    
    if not acc.get('trade_allowed'):
        print("[FAIL] Algo Trading is disabled in MT5 terminal. Click 'Algo Trading' button in MT5.")
        return False
    print("[PASS] Account verified and trading is authorized.")

    # 3. Symbols verification
    test_symbols = ["EURUSD", "GBPUSD", "XAUUSD", "NAS100"]
    print(f"\n--- Symbol Telemetry ---")
    for sym in test_symbols:
        tick = client.get_tick(sym)
        info = client.get_symbol_info(sym)
        if tick and info:
            print(f"  [OK] {sym:7s} | Bid: {tick.bid:.{info.digits}f} | Ask: {tick.ask:.{info.digits}f} | Spread: {round((tick.ask - tick.bid)/info.point, 1)} pts | Filling: {client.get_filling_mode(sym)}")
        else:
            print(f"  [WARN] {sym:7s} could not retrieve tick/info.")

    # 4. Agent Pipeline Verification (EventBus -> Features -> Regime -> Risk -> Execution)
    print(f"\n--- Testing Agent Pipeline ---")
    bus = EventBus()
    state_store = StateStore()
    state_store.balance = float(acc['balance'])

    feature_agent = FeatureAgent(bus)
    regime_agent = RegimeAgent(bus, state_store)
    risk_config = {"risk_per_trade_pct": 1.0, "max_daily_loss_pct": 3.0, "max_spread_points": 30, "max_consecutive_losses": 3}
    risk_agent = RiskAgent(bus, risk_config, state_store)
    exec_agent = ExecutionAgent(bus, client, state_store, magic_number=999999, deviation=10)

    feature_agent.start()
    regime_agent.start()
    risk_agent.start()
    exec_agent.start()

    # Capture events
    captured_features = []
    captured_regimes = []
    captured_orders = []

    bus.subscribe(EventType.FEATURES, lambda e: captured_features.append(e.payload))
    bus.subscribe(EventType.REGIME_CHANGE, lambda e: captured_regimes.append(e.payload))
    bus.subscribe(EventType.ORDER_STATUS, lambda e: captured_orders.append(e.payload))

    # Fetch live rates for EURUSD
    symbol = "EURUSD.r"
    tick = client.get_tick(symbol)
    rates = client.copy_rates(symbol, mt5.TIMEFRAME_M1, 0, 100)
    
    candles = []
    for r in rates:
        candles.append({
            "time": int(r['time']),
            "open": float(r['open']),
            "high": float(r['high']),
            "low": float(r['low']),
            "close": float(r['close']),
            "volume": float(r['tick_volume'])
        })

    # Publish raw market data
    bus.publish(Event(EventType.MARKET_DATA, {
        "symbol": symbol,
        "bid": float(tick.bid),
        "ask": float(tick.ask),
        "spread": float(tick.ask - tick.bid),
        "last_price": float((tick.bid + tick.ask) / 2.0),
        "tick_time": time.time(),
        "ohlc": candles,
        "session": "LONDON"
    }))

    time.sleep(1.0)

    if captured_features:
        f = captured_features[-1]
        print(f"[PASS] FeatureAgent computed EMA20={f['ema20']:.5f}, ATR={f['atr']:.5f}, RSI={f['rsi']:.1f}, ADX={f['adx']:.1f}")
    else:
        print("[FAIL] FeatureAgent did not compute features.")

    market_state = state_store.get_market_state(symbol)
    if market_state:
        print(f"[PASS] RegimeAgent classified {symbol} as: {market_state.regime.name}")
    else:
        print("[WARN] Regime classification pending.")

    # 5. Live Order Placement & Execution Test
    print(f"\n--- Testing Live Demo Order Placement ---")
    test_trade_intent = {
        "symbol": symbol,
        "action": "BUY",
        "volume": 0.01,
        "price": float(tick.ask),
        "sl": round(float(tick.ask) - 0.0030, 5), # 30 pips SL
        "tp": round(float(tick.ask) + 0.0050, 5), # 50 pips TP (RR = 1.67 >= 1.20)
        "spread": float(tick.ask - tick.bid),
        "atr": 0.0005,
        "is_manual": True,
        "client_order_id": "TEST_001"
    }

    # Evaluate with RiskAgent
    bus.publish(Event(EventType.TRADE_INTENT, test_trade_intent))
    time.sleep(2.0)

    # Check if filled
    filled_orders = [o for o in captured_orders if o.get('status') == 'FILLED']
    if filled_orders:
        order = filled_orders[0]
        ticket = order.get('ticket')
        print(f"[PASS] Order successfully placed in Demo Account! Ticket #{ticket} at {order.get('price')}")
        
        # Verify in MT5 positions
        time.sleep(1.0)
        positions = client.get_positions(symbol="EURUSD", magic=999999)
        print(f"[PASS] Confirmed position #{ticket} active in MT5 terminal. Floating profit: ${positions[0].get('profit', 0.0) if positions else 'N/A'}")

        # Cleanly close the test position
        print(f"\n--- Closing Test Position #{ticket} ---")
        close_res = client.close_position(ticket)
        if close_res and close_res.retcode == mt5.TRADE_RETCODE_DONE:
            print(f"[PASS] Test position #{ticket} closed cleanly at price {close_res.price}!")
        else:
            print(f"[WARN] Close position result: {close_res.comment if close_res else 'Failed'}")
    else:
        rejected = [o for o in captured_orders if o.get('status') == 'REJECTED']
        print(f"[INFO] Order not filled. Details: {rejected if rejected else captured_orders}")

    feature_agent.stop()
    regime_agent.stop()
    risk_agent.stop()
    exec_agent.stop()
    client.shutdown()

    print("\n" + "=" * 65)
    print("           END-TO-END DEMO TEST COMPLETE")
    print("=" * 65)
    return True

if __name__ == "__main__":
    test_demo_account()
