import os
import sys
import time
import logging
import numpy as np
import pandas as pd
import sqlite3

# Ensure mt5_trading_system is in the python path
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from core.event_bus import EventBus, Event, EventType
from core.state import StateStore, MarketRegime, MarketState
from agents.base_agent import BaseAgent
from agents.feature_agent import FeatureAgent
from agents.regime_agent import RegimeAgent
from agents.strategy_agent import StrategyAgent
from agents.risk_agent import RiskAgent
from agents.audit_agent import AuditAgent

from strategies.legacy.uptrend import UptrendStrategy
from strategies.legacy.downtrend import DowntrendStrategy
from strategies.legacy.sideways import SidewaysStrategy

# Configure Logger for Backtester
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("mt5_agent_system.backtester")

class BacktestExecutionAgent(BaseAgent):
    def __init__(self, event_bus: EventBus, state_store: StateStore):
        super().__init__("BacktestExecutionAgent", event_bus)
        self.state_store = state_store
        self.open_positions = []
        self.closed_trades = []
        self.pending_orders = []
        self.bus.subscribe(EventType.ORDER_APPROVED, self.handle_order_approved)
        
    def start(self):
        self.is_running = True
        
    def stop(self):
        self.is_running = False
        
    def handle_order_approved(self, event: Event):
        intent = event.payload
        if len(self.open_positions) + len(self.pending_orders) >= 2:
            return
        
        import uuid
        client_order_id = intent.get('client_order_id', str(uuid.uuid4())[:8])
        intent['client_order_id'] = client_order_id
        
        self.pending_orders.append(intent)
        logger.info(f"[SIMULATED BROKER] Approved order queued: {intent['action']} of {intent['symbol']} at {intent['price']:.5f}. ClientID: {client_order_id}")
        
        self.bus.publish(Event(EventType.ORDER_STATUS, {
            "client_order_id": client_order_id,
            "symbol": intent['symbol'],
            "action": intent['action'],
            "volume": intent['volume'],
            "price": intent['price'],
            "sl": intent['sl'],
            "tp": intent['tp'],
            "status": "PENDING",
            "timestamp": time.time()
        }))

    def update_and_check_sl_tp(self, current_candle):
        high = current_candle['high']
        low = current_candle['low']
        close = current_candle['close']
        open_price = current_candle['open']
        time_curr = current_candle['time']
        
        # 1. Delayed fill simulation (fills at open of next candle + slippage)
        filled_orders = []
        for order in self.pending_orders:
            symbol = order['symbol']
            action = order['action']
            volume = order['volume']
            spread = order.get('spread', 0.0001)
            cid = order['client_order_id']
            
            # Slippage: random 0.1 to 0.5 spread points
            slippage = np.random.uniform(0.1, 0.5) * spread
            entry_price = open_price + slippage if action == 'BUY' else open_price - slippage
            
            orig_price = order['price']
            orig_sl = order['sl']
            orig_tp = order['tp']
            
            sl_dist = abs(orig_price - orig_sl)
            tp_dist = abs(orig_price - orig_tp)
            
            sl = entry_price - sl_dist if action == 'BUY' else entry_price + sl_dist
            tp = entry_price + tp_dist if action == 'BUY' else entry_price - tp_dist
            
            # 15% probability of a partial fill
            is_partial = np.random.random() < 0.15 and volume > 0.02
            if is_partial:
                fill_pct = np.random.uniform(0.3, 0.7)
                filled_vol = max(0.01, round(volume * fill_pct, 2))
                residual_vol = round(volume - filled_vol, 2)
                
                if filled_vol > 0.01 and residual_vol > 0.01:
                    pos = {
                        "client_order_id": cid,
                        "symbol": symbol,
                        "action": action,
                        "volume": filled_vol,
                        "entry_price": entry_price,
                        "sl": sl,
                        "tp": tp,
                        "status": "OPEN",
                        "entry_time": time_curr,
                        "pnl": 0.0
                    }
                    self.open_positions.append(pos)
                    logger.info(f"[SIMULATED BROKER] Partial Fill: {action} {filled_vol} lots filled, {residual_vol} lots remaining | SL: {sl:.5f} | TP: {tp:.5f}")
                    
                    # Publish PARTIAL status
                    self.bus.publish(Event(EventType.ORDER_STATUS, {
                        "client_order_id": cid,
                        "symbol": symbol,
                        "action": action,
                        "volume": filled_vol,
                        "price": entry_price,
                        "sl": sl,
                        "tp": tp,
                        "status": "PARTIAL",
                        "timestamp": time_curr
                    }))
                    
                    # 50% chance residual is left pending, 50% chance it is cancelled
                    if np.random.random() < 0.5:
                        order['volume'] = residual_vol
                        logger.info(f"[SIMULATED BROKER] Residual volume {residual_vol} left PENDING.")
                    else:
                        filled_orders.append(order)
                        logger.info(f"[SIMULATED BROKER] Residual volume {residual_vol} CANCELLED by broker.")
                        self.bus.publish(Event(EventType.ORDER_STATUS, {
                            "client_order_id": cid,
                            "symbol": symbol,
                            "action": action,
                            "volume": residual_vol,
                            "price": entry_price,
                            "sl": sl,
                            "tp": tp,
                            "status": "CANCELLED",
                            "timestamp": time_curr
                        }))
                else:
                    is_partial = False # Fall back to full fill
            
            if not is_partial:
                pos = {
                    "client_order_id": cid,
                    "symbol": symbol,
                    "action": action,
                    "volume": volume,
                    "entry_price": entry_price,
                    "sl": sl,
                    "tp": tp,
                    "status": "OPEN",
                    "entry_time": time_curr,
                    "pnl": 0.0
                }
                self.open_positions.append(pos)
                filled_orders.append(order)
                logger.info(f"[SIMULATED BROKER] Delayed Fill: {action} {volume} lots at {entry_price:.5f} (slippage: {slippage:.5f}) | SL: {sl:.5f} | TP: {tp:.5f}")
                
                # Publish FILLED status
                self.bus.publish(Event(EventType.ORDER_STATUS, {
                    "client_order_id": cid,
                    "symbol": symbol,
                    "action": action,
                    "volume": volume,
                    "price": entry_price,
                    "sl": sl,
                    "tp": tp,
                    "status": "FILLED",
                    "timestamp": time_curr
                }))
            
        for order in filled_orders:
            self.pending_orders.remove(order)
            
        # 2. Check SL/TP triggers for active positions
        to_close = []
        for pos in self.open_positions:
            pnl = 0.0
            triggered = False
            exit_price = close
            
            multiplier = 100000.0 if pos['action'] == 'BUY' else -100000.0
            if "XAU" in pos['symbol']:
                multiplier = 100.0 if pos['action'] == 'BUY' else -100.0
            elif "NAS" in pos['symbol']:
                multiplier = 10.0 if pos['action'] == 'BUY' else -10.0
            
            if pos['action'] == 'BUY':
                if low <= pos['sl']:
                    triggered = True
                    exit_price = pos['sl']
                elif high >= pos['tp']:
                    triggered = True
                    exit_price = pos['tp']
            elif pos['action'] == 'SELL':
                if high >= pos['sl']:
                    triggered = True
                    exit_price = pos['sl']
                elif low <= pos['tp']:
                    triggered = True
                    exit_price = pos['tp']
                    
            if triggered:
                pnl = (exit_price - pos['entry_price']) * pos['volume'] * multiplier
                pos['pnl'] = pnl
                pos['status'] = 'CLOSED'
                pos['exit_price'] = exit_price
                pos['exit_time'] = time_curr
                to_close.append(pos)
                
        for pos in to_close:
            self.open_positions.remove(pos)
            self.closed_trades.append(pos)
            
            # Update state store balance
            self.state_store.balance += pos['pnl']
            self.state_store.daily_pnl += pos['pnl']
            
            if pos['pnl'] < 0:
                self.state_store.consecutive_losses += 1
            else:
                self.state_store.consecutive_losses = 0
                
            logger.info(f"[SIMULATED BROKER] Closed {pos['action']} trade on {pos['symbol']} at {pos['exit_price']:.5f} | PnL: ${pos['pnl']:.2f} | Balance: ${self.state_store.balance:.2f} | Consecutive Losses: {self.state_store.consecutive_losses}")
            
            # Publish CLOSED status
            self.bus.publish(Event(EventType.ORDER_STATUS, {
                "client_order_id": pos["client_order_id"],
                "symbol": pos["symbol"],
                "action": pos["action"],
                "volume": pos["volume"],
                "price": pos["exit_price"],
                "sl": pos["sl"],
                "tp": pos["tp"],
                "status": "CLOSED",
                "pnl": pos["pnl"],
                "timestamp": pos["exit_time"]
            }))

def generate_synthetic_candles():
    np.random.seed(42)
    candles = []
    current_time = time.time() - 1000 * 60
    price = 1.1000
    
    # 1. Sideways (0-200)
    for i in range(200):
        change = np.random.normal(0, 0.0002)
        open_p = price
        close_p = price + change
        high_p = max(open_p, close_p) + abs(np.random.normal(0.0001, 0.00005))
        low_p = min(open_p, close_p) - abs(np.random.normal(0.0001, 0.00005))
        candles.append({
            "time": int(current_time + i * 60),
            "open": float(open_p),
            "high": float(high_p),
            "low": float(low_p),
            "close": float(close_p),
            "volume": 100.0
        })
        price = close_p
        
    # 2. Uptrend (200-400)
    for i in range(200):
        change = np.random.normal(0.0004, 0.0002)
        open_p = price
        close_p = price + change
        high_p = max(open_p, close_p) + abs(np.random.normal(0.0001, 0.00005))
        low_p = min(open_p, close_p) - abs(np.random.normal(0.0001, 0.00005))
        candles.append({
            "time": int(current_time + (200 + i) * 60),
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "close": close_p,
            "volume": 150.0
        })
        price = close_p

    # 3. Downtrend (400-600)
    for i in range(200):
        change = np.random.normal(-0.0004, 0.0002)
        open_p = price
        close_p = price + change
        high_p = max(open_p, close_p) + abs(np.random.normal(0.0001, 0.00005))
        low_p = min(open_p, close_p) - abs(np.random.normal(0.0001, 0.00005))
        candles.append({
            "time": int(current_time + (400 + i) * 60),
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "close": close_p,
            "volume": 150.0
        })
        price = close_p

    # 4. Volatile (600-700)
    for i in range(100):
        change = np.random.normal(0, 0.0015)
        open_p = price
        close_p = price + change
        high_p = max(open_p, close_p) + abs(np.random.normal(0.0012, 0.0005))
        low_p = min(open_p, close_p) - abs(np.random.normal(0.0012, 0.0005))
        candles.append({
            "time": int(current_time + (600 + i) * 60),
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "close": close_p,
            "volume": 250.0
        })
        price = close_p
        
    # 5. News / Sideways (700-800)
    for i in range(100):
        change = np.random.normal(0, 0.0001)
        open_p = price
        close_p = price + change
        high_p = max(open_p, close_p) + abs(np.random.normal(0.0001, 0.00005))
        low_p = min(open_p, close_p) - abs(np.random.normal(0.0001, 0.00005))
        candles.append({
            "time": int(current_time + (700 + i) * 60),
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "close": close_p,
            "volume": 50.0
        })
        price = close_p
        
    return candles

def run_backtest():
    logger.info("Initializing backtester components...")
    
    # 1. Setup EventBus and StateStore
    event_bus = EventBus()
    state_store = StateStore()
    
    # 2. Setup DB path
    db_path = "data/backtest_system.db"
    if os.path.exists(db_path):
        try:
            os.remove(db_path)
        except Exception:
            pass
            
    # 3. Setup Agents
    feature_agent = FeatureAgent(event_bus)
    regime_agent = RegimeAgent(event_bus, state_store)
    
    strategies = {
        MarketRegime.UPTREND: UptrendStrategy(),
        MarketRegime.DOWNTREND: DowntrendStrategy(),
        MarketRegime.SIDEWAYS: SidewaysStrategy(),
    }
    strategy_agent = StrategyAgent(event_bus, state_store, strategies)
    
    risk_config = {
        "max_daily_loss_pct": 3.0,
        "max_spread_points": 20,
        "max_consecutive_losses": 3,
        "atr_threshold": 0.0012,
        "risk_per_trade_pct": 1.0 # 1.0% risk per trade
    }
    risk_agent = RiskAgent(event_bus, risk_config, state_store)
    audit_agent = AuditAgent(event_bus, db_path)
    
    backtest_broker = BacktestExecutionAgent(event_bus, state_store)
    
    # Start all agents
    feature_agent.start()
    regime_agent.start()
    strategy_agent.start()
    risk_agent.start()
    audit_agent.start()
    backtest_broker.start()
    
    # Generate candles
    candles = generate_synthetic_candles()
    logger.info(f"Generated {len(candles)} candles. Starting replay loop...")
    
    # Track regime counts to verify accuracy
    regime_counts = {reg: 0 for reg in MarketRegime}
    
    for idx, candle in enumerate(candles):
        # Simulate normal vs volatile vs news spread
        if 600 <= idx < 700:
            spread = 0.00015 # 15 points (slight volatility widening)
        elif idx >= 730 and idx < 765:
            spread = 0.0008 # 80 points (major news spread spike)
        else:
            spread = 0.0001 # 10 points (normal spread)
            
        tick_time = float(candle['time'])
        bid = candle['close'] - spread / 2.0
        ask = candle['close'] + spread / 2.0
        
        # Get historical slice
        slice_start = max(0, idx - 499)
        ohlc_slice = candles[slice_start : idx + 1]
        
        # Determine session based on hour
        hour = (idx % 24)
        if 8 <= hour < 13:
            session = "LONDON"
        elif 13 <= hour < 17:
            session = "LONDON_NY_OVERLAP"
        elif 17 <= hour < 21:
            session = "NEW_YORK"
        elif 21 <= hour or hour < 0:
            session = "SYDNEY"
        else:
            session = "TOKYO"
            
        market_data_event = {
            "type": "MARKET_DATA",
            "symbol": "EURUSD",
            "bid": bid,
            "ask": ask,
            "spread": spread,
            "last_price": candle['close'],
            "tick_time": tick_time,
            "ohlc": ohlc_slice,
            "session": session
        }
        
        # Publish market data
        event_bus.publish(Event(EventType.MARKET_DATA, market_data_event))
        
        # Update/check SL & TP
        backtest_broker.update_and_check_sl_tp(candle)
        
        # Count regime states
        current_state = state_store.get_market_state("EURUSD")
        if current_state:
            regime_counts[current_state.regime] += 1
            
    # Stop agents
    feature_agent.stop()
    regime_agent.stop()
    strategy_agent.stop()
    risk_agent.stop()
    audit_agent.stop()
    backtest_broker.stop()
    
    # Calculate performance metrics
    trades = backtest_broker.closed_trades
    total_trades = len(trades)
    wins = [t for t in trades if t['pnl'] > 0]
    losses = [t for t in trades if t['pnl'] < 0]
    win_rate = len(wins) / total_trades if total_trades > 0 else 0
    total_pnl = sum([t['pnl'] for t in trades])
    
    # Calculate Max Drawdown
    balance = 10000.0 # starting balance
    balance_history = [balance]
    for t in trades:
        balance += t['pnl']
        balance_history.append(balance)
        
    peak = balance_history[0]
    max_dd = 0.0
    for bal in balance_history:
        if bal > peak:
            peak = bal
        dd = (peak - bal) / peak
        if dd > max_dd:
            max_dd = dd
            
    avg_win = sum([t['pnl'] for t in wins]) / len(wins) if len(wins) > 0 else 0
    avg_loss = sum([t['pnl'] for t in losses]) / len(losses) if len(losses) > 0 else 0
    expectancy = (win_rate * avg_win) + ((1 - win_rate) * avg_loss) if total_trades > 0 else 0
    
    print("\n" + "="*50)
    print("                BACKTEST RESULTS")
    print("="*50)
    print(f"Total Candles Replayed : {len(candles)}")
    print(f"Total Trades Taken     : {total_trades}")
    print(f"Winning Trades         : {len(wins)}")
    print(f"Losing Trades          : {len(losses)}")
    print(f"Win Rate               : {win_rate * 100:.2f}%")
    print(f"Total PnL              : ${total_pnl:.2f}")
    print(f"Max Drawdown           : {max_dd * 100:.2f}%")
    print(f"Expectancy             : ${expectancy:.2f}")
    print("-"*50)
    print("Regime Detection Counts:")
    for reg, cnt in regime_counts.items():
        print(f"  {reg.name:<10}: {cnt} bars")
    print("="*50 + "\n")
    
    # Verify database insertion
    logger.info("Verifying database insertion...")
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    
    features_count = cur.execute("SELECT COUNT(*) FROM features").fetchone()[0]
    regimes_count = cur.execute("SELECT COUNT(*) FROM regimes").fetchone()[0]
    trades_count = cur.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
    errors_count = cur.execute("SELECT COUNT(*) FROM errors").fetchone()[0]
    conn.close()
    
    logger.info(f"Database statistics: Features: {features_count}, Regimes: {regimes_count}, Trades logged: {trades_count}, Errors logged: {errors_count}")
    
    # Assert regimes were classified
    assert regime_counts[MarketRegime.SIDEWAYS] > 0, "Sideways regime not detected"
    assert regime_counts[MarketRegime.UPTREND] > 0, "Uptrend regime not detected"
    assert regime_counts[MarketRegime.DOWNTREND] > 0, "Downtrend regime not detected"
    assert regime_counts[MarketRegime.NEWS] > 0, "News regime not detected"
    assert features_count > 0, "Features DB logging failed"
    assert regimes_count > 0, "Regimes DB logging failed"
    logger.info("Backtest verification PASSED successfully!")

if __name__ == "__main__":
    run_backtest()
