import sqlite3
import os
import time
import logging

logger = logging.getLogger("mt5_agent_system.db_logger")

class DBLogger:
    def __init__(self, db_path="data/trading_system.db", pg_config=None):
        self.db_path = db_path
        self.pg_config = pg_config
        self.db_type = 'sqlite'
        
        if pg_config:
            try:
                import psycopg2
                # Validate postgres connection credentials
                conn = psycopg2.connect(**pg_config)
                conn.close()
                self.db_type = 'postgres'
                logger.info("Successfully established connection to PostgreSQL database.")
            except Exception as e:
                logger.error(f"Failed to connect to PostgreSQL ({e}). Falling back to SQLite.")
        
        if self.db_type == 'sqlite':
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
            
        self.init_db()

    def get_connection(self):
        if self.db_type == 'postgres':
            import psycopg2
            return psycopg2.connect(**self.pg_config)
        else:
            return sqlite3.connect(self.db_path)

    def init_db(self):
        try:
            trades_sql = """
                CREATE TABLE IF NOT EXISTS trades (
                    id SERIAL PRIMARY KEY,
                    symbol VARCHAR(50),
                    action VARCHAR(20),
                    volume DOUBLE PRECISION,
                    price DOUBLE PRECISION,
                    sl DOUBLE PRECISION,
                    tp DOUBLE PRECISION,
                    pnl DOUBLE PRECISION,
                    status VARCHAR(50),
                    timestamp DOUBLE PRECISION
                )
            """ if self.db_type == 'postgres' else """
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
            """
            
            features_sql = """
                CREATE TABLE IF NOT EXISTS features (
                    id SERIAL PRIMARY KEY,
                    timestamp DOUBLE PRECISION,
                    symbol VARCHAR(50),
                    ema20 DOUBLE PRECISION,
                    ema50 DOUBLE PRECISION,
                    ema200 DOUBLE PRECISION,
                    atr DOUBLE PRECISION,
                    rsi DOUBLE PRECISION,
                    adx DOUBLE PRECISION,
                    macd DOUBLE PRECISION,
                    spread DOUBLE PRECISION,
                    is_consolidating INTEGER
                )
            """ if self.db_type == 'postgres' else """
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
            """
            
            regimes_sql = """
                CREATE TABLE IF NOT EXISTS regimes (
                    id SERIAL PRIMARY KEY,
                    timestamp DOUBLE PRECISION,
                    symbol VARCHAR(50),
                    regime VARCHAR(50)
                )
            """ if self.db_type == 'postgres' else """
                CREATE TABLE IF NOT EXISTS regimes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL,
                    symbol TEXT,
                    regime TEXT
                )
            """
            
            errors_sql = """
                CREATE TABLE IF NOT EXISTS errors (
                    id SERIAL PRIMARY KEY,
                    timestamp DOUBLE PRECISION,
                    component VARCHAR(100),
                    message TEXT
                )
            """ if self.db_type == 'postgres' else """
                CREATE TABLE IF NOT EXISTS errors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL,
                    component TEXT,
                    message TEXT
                )
            """
            
            with self.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(trades_sql)
                cursor.execute(features_sql)
                cursor.execute(regimes_sql)
                cursor.execute(errors_sql)
                conn.commit()
            logger.info(f"Database ({self.db_type}) initialized successfully.")
        except Exception as e:
            logger.error(f"Failed to initialize DB tables: {e}")

    def _execute_query(self, query, params=()):
        if self.db_type == 'postgres':
            query = query.replace('?', '%s')
        
        try:
            with self.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(query, params)
                
                last_id = None
                if "INSERT" in query.upper():
                    if self.db_type == 'postgres':
                        cursor.execute("SELECT LASTVAL()")
                        last_id = cursor.fetchone()[0]
                    else:
                        last_id = cursor.lastrowid
                        
                conn.commit()
                return last_id
        except Exception as e:
            logger.error(f"Query execution error: {e} | Query: {query}")
            return None

    def log_trade(self, symbol, action, volume, price, sl, tp, pnl, status, timestamp=None):
        if timestamp is None:
            timestamp = time.time()
        query = """
            INSERT INTO trades (symbol, action, volume, price, sl, tp, pnl, status, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        return self._execute_query(query, (symbol, action, volume, price, sl, tp, pnl, status, timestamp))

    def update_trade_status_by_id(self, trade_id, status, pnl=None):
        if pnl is not None:
            query = "UPDATE trades SET status = ?, pnl = ? WHERE id = ?"
            self._execute_query(query, (status, pnl, trade_id))
        else:
            query = "UPDATE trades SET status = ? WHERE id = ?"
            self._execute_query(query, (status, trade_id))

    def reconcile_partial_fill_by_id(self, trade_id, filled_volume):
        query = "UPDATE trades SET status = 'OPEN', volume = ? WHERE id = ?"
        self._execute_query(query, (filled_volume, trade_id))

    def log_features(self, timestamp, symbol, ema20, ema50, ema200, atr, rsi, adx, macd, spread, is_consolidating):
        query = """
            INSERT INTO features (timestamp, symbol, ema20, ema50, ema200, atr, rsi, adx, macd, spread, is_consolidating)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        self._execute_query(query, (timestamp, symbol, ema20, ema50, ema200, atr, rsi, adx, macd, spread, int(is_consolidating)))

    def log_regime(self, timestamp, symbol, regime):
        query = """
            INSERT INTO regimes (timestamp, symbol, regime)
            VALUES (?, ?, ?)
        """
        self._execute_query(query, (timestamp, symbol, regime))

    def log_error(self, component, message, timestamp=None):
        if timestamp is None:
            timestamp = time.time()
        query = """
            INSERT INTO errors (timestamp, component, message)
            VALUES (?, ?, ?)
        """
        self._execute_query(query, (timestamp, component, message))
