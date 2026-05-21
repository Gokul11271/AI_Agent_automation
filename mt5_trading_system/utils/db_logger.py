import sqlite3
import os
import time
import logging

logger = logging.getLogger("mt5_agent_system.db_logger")

class DBLogger:
    def __init__(self, db_path="data/trading_system.db"):
        self.db_path = db_path
        # Ensure data directory exists
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self.init_db()

    def get_connection(self):
        return sqlite3.connect(self.db_path)

    def init_db(self):
        try:
            with self.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS trades (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        symbol TEXT,
                        action TEXT,
                        volume REAL,
                        price REAL,
                        sl REAL,
                        tp REAL,
                        pnl REAL,
                        status TEXT,
                        timestamp REAL
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS features (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp REAL,
                        symbol TEXT,
                        ema20 REAL,
                        ema50 REAL,
                        ema200 REAL,
                        atr REAL,
                        rsi REAL,
                        adx REAL,
                        macd REAL,
                        spread REAL,
                        is_consolidating INTEGER
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS regimes (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp REAL,
                        symbol TEXT,
                        regime TEXT
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS errors (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp REAL,
                        component TEXT,
                        message TEXT
                    )
                """)
                conn.commit()
            logger.info(f"SQLite Database initialized at {self.db_path}")
        except Exception as e:
            logger.error(f"Failed to initialize SQLite DB: {e}")

    def log_trade(self, symbol, action, volume, price, sl, tp, pnl, status, timestamp=None):
        if timestamp is None:
            timestamp = time.time()
        try:
            with self.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    INSERT INTO trades (symbol, action, volume, price, sl, tp, pnl, status, timestamp)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (symbol, action, volume, price, sl, tp, pnl, status, timestamp))
                conn.commit()
                return cursor.lastrowid
        except Exception as e:
            logger.error(f"Error logging trade to DB: {e}")
            return None

    def update_trade_status_by_id(self, trade_id, status, pnl=None):
        try:
            with self.get_connection() as conn:
                if pnl is not None:
                    conn.execute("UPDATE trades SET status = ?, pnl = ? WHERE id = ?", (status, pnl, trade_id))
                else:
                    conn.execute("UPDATE trades SET status = ? WHERE id = ?", (status, trade_id))
                conn.commit()
        except Exception as e:
            logger.error(f"Error updating trade status by ID in DB: {e}")

    def reconcile_partial_fill_by_id(self, trade_id, filled_volume):
        try:
            with self.get_connection() as conn:
                conn.execute("UPDATE trades SET status = 'OPEN', volume = ? WHERE id = ?", (filled_volume, trade_id))
                conn.commit()
        except Exception as e:
            logger.error(f"Error reconciling partial fill by ID in DB: {e}")

    def log_features(self, timestamp, symbol, ema20, ema50, ema200, atr, rsi, adx, macd, spread, is_consolidating):
        try:
            with self.get_connection() as conn:
                conn.execute("""
                    INSERT INTO features (timestamp, symbol, ema20, ema50, ema200, atr, rsi, adx, macd, spread, is_consolidating)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (timestamp, symbol, ema20, ema50, ema200, atr, rsi, adx, macd, spread, int(is_consolidating)))
                conn.commit()
        except Exception as e:
            logger.error(f"Error logging features to DB: {e}")

    def log_regime(self, timestamp, symbol, regime):
        try:
            with self.get_connection() as conn:
                conn.execute("""
                    INSERT INTO regimes (timestamp, symbol, regime)
                    VALUES (?, ?, ?)
                """, (timestamp, symbol, regime))
                conn.commit()
        except Exception as e:
            logger.error(f"Error logging regime to DB: {e}")

    def log_error(self, component, message, timestamp=None):
        if timestamp is None:
            timestamp = time.time()
        try:
            with self.get_connection() as conn:
                conn.execute("""
                    INSERT INTO errors (timestamp, component, message)
                    VALUES (?, ?, ?)
                """, (timestamp, component, message))
                conn.commit()
        except Exception as e:
            logger.error(f"Error logging error to DB: {e}")
