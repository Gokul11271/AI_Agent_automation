from enum import Enum
from dataclasses import dataclass
from typing import Optional

class MarketRegime(Enum):
    SIDEWAYS = 1
    UPTREND = 2
    DOWNTREND = 3
    VOLATILE = 4
    NEWS = 5

@dataclass
class MarketState:
    symbol: str
    regime: MarketRegime
    current_price: float
    spread: float
    atr: float
    adx: float
    ema_20: float
    ema_50: float
    ema_200: float
    rsi: float
    macd: float
    macd_signal: float
    macd_hist: float
    bb_upper: float
    bb_middle: float
    bb_lower: float
    is_consolidating: bool
    session: str
    current_volatility: float
    timestamp: float
    ohlc: list

class StateStore:
    def __init__(self):
        self.market_states = {} # symbol -> MarketState
        self.open_positions = {}
        self.daily_pnl = 0.0          # Realized daily P&L in account currency
        self.daily_start_balance = 0.0 # Day-start equity/balance baseline
        self.daily_loss_lockout = False
        self.consecutive_losses = 0
        self.balance = 10000.0
        self.active_regime = MarketRegime.SIDEWAYS

    def update_market_state(self, symbol: str, state: MarketState):
        self.market_states[symbol] = state
        self.active_regime = state.regime
        
    def get_market_state(self, symbol: str) -> Optional[MarketState]:
        return self.market_states.get(symbol)

    def get_floating_pnl(self) -> float:
        """Returns total current floating P&L across all open positions."""
        total = 0.0
        for pos in self.open_positions.values():
            total += float(pos.get('pnl', 0.0))
        return total

    def get_daily_loss_pct(self, include_floating: bool = True) -> float:
        """
        Calculates daily loss percentage against baseline.
        Returns positive value if in loss, e.g. 2.5 means 2.5% loss.
        """
        baseline = self.daily_start_balance if self.daily_start_balance > 0 else self.balance
        if baseline <= 0:
            return 0.0
            
        total_pnl = self.daily_pnl
        if include_floating:
            total_pnl += self.get_floating_pnl()
            
        if total_pnl < 0:
            return (abs(total_pnl) / baseline) * 100.0
        return 0.0

    def recover_state(self, db_path="data/trading_system.db", mt5_client=None):
        import sqlite3
        import os
        import datetime
        
        # If live MT5 client is available, synchronize active positions directly with the broker terminal
        if mt5_client and not getattr(mt5_client, 'mock_mode', True):
            try:
                acc = mt5_client.get_account_info()
                if acc and 'balance' in acc:
                    self.balance = float(acc['balance'])
                    if self.daily_start_balance <= 0:
                        self.daily_start_balance = self.balance
                
                live_positions = mt5_client.get_positions()
                self.open_positions.clear()
                for pos in live_positions:
                    ticket = pos.get('ticket')
                    self.open_positions[ticket] = {
                        "id": ticket,
                        "ticket": ticket,
                        "symbol": pos.get('symbol'),
                        "action": "BUY" if pos.get('type') == 0 else "SELL",
                        "volume": pos.get('volume', 0.0),
                        "price": pos.get('price_open', 0.0),
                        "sl": pos.get('sl', 0.0),
                        "tp": pos.get('tp', 0.0),
                        "pnl": pos.get('profit', 0.0),
                        "magic": pos.get('magic'),
                        "status": "OPEN"
                    }
            except Exception:
                pass

        if not os.path.exists(db_path):
            if self.daily_start_balance <= 0:
                self.daily_start_balance = self.balance
            return
            
        try:
            conn = sqlite3.connect(db_path)
            cursor = conn.cursor()
            
            # Ensure daily_state table exists for persistent baseline
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS daily_state (
                    date_str TEXT PRIMARY KEY,
                    start_balance REAL,
                    lockout INTEGER
                )
            """)
            
            today_str = datetime.date.today().isoformat()
            cursor.execute("SELECT start_balance, lockout FROM daily_state WHERE date_str = ?", (today_str,))
            row = cursor.fetchone()
            if row:
                self.daily_start_balance = float(row[0])
                self.daily_loss_lockout = bool(row[1])
            else:
                self.daily_start_balance = self.balance
                cursor.execute("INSERT OR REPLACE INTO daily_state VALUES (?, ?, ?)",
                               (today_str, self.daily_start_balance, 0))
                conn.commit()

            # 1. Recover open positions from DB only if MT5 client was not used or in mock mode
            if not mt5_client or getattr(mt5_client, 'mock_mode', True):
                cursor.execute("SELECT id, symbol, action, volume, price, sl, tp, pnl, status FROM trades WHERE status IN ('OPEN', 'FILLED')")
                rows = cursor.fetchall()
                for r in rows:
                    trade_id, symbol, action, volume, price, sl, tp, pnl, status = r
                    self.open_positions[trade_id] = {
                        "id": trade_id,
                        "symbol": symbol,
                        "action": action,
                        "volume": volume,
                        "price": price,
                        "sl": sl,
                        "tp": tp,
                        "pnl": pnl,
                        "status": status
                    }
            
            # 2. Count consecutive losses
            cursor.execute("SELECT pnl FROM trades WHERE status = 'CLOSED' ORDER BY id DESC LIMIT 5")
            recent_pnls = cursor.fetchall()
            losses = 0
            for (p_val,) in recent_pnls:
                if p_val is not None and p_val < 0:
                    losses += 1
                elif p_val is not None and p_val >= 0:
                    break
            self.consecutive_losses = losses
            
            # 3. Sum daily realized PnL in account currency
            sod = int(datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
            cursor.execute("SELECT SUM(pnl) FROM trades WHERE timestamp >= ? AND status = 'CLOSED'", (sod,))
            val = cursor.fetchone()[0]
            self.daily_pnl = float(val) if val is not None else 0.0
            
            # 4. Set balance if not already set from MT5
            if not mt5_client or getattr(mt5_client, 'mock_mode', True):
                cursor.execute("SELECT SUM(pnl) FROM trades WHERE status = 'CLOSED'")
                total_closed_pnl = cursor.fetchone()[0]
                if total_closed_pnl is not None:
                    self.balance = 10000.0 + float(total_closed_pnl)
            
            conn.close()
        except Exception:
            pass

    def persist_daily_state(self, db_path="data/trading_system.db"):
        import sqlite3
        import datetime
        try:
            today_str = datetime.date.today().isoformat()
            conn = sqlite3.connect(db_path)
            cursor = conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS daily_state (
                    date_str TEXT PRIMARY KEY,
                    start_balance REAL,
                    lockout INTEGER
                )
            """)
            cursor.execute("INSERT OR REPLACE INTO daily_state VALUES (?, ?, ?)",
                           (today_str, self.daily_start_balance, 1 if self.daily_loss_lockout else 0))
            conn.commit()
            conn.close()
        except Exception:
            pass

