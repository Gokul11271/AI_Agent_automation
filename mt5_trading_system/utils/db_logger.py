import logging
import os
import sqlite3
import threading
import time

logger = logging.getLogger("mt5_agent_system.db_logger")

# Trade row lifecycle:
#   PENDING -> OPEN -> CLOSED          normal path
#   PENDING -> REJECTED                broker/preflight refused it
#   PENDING -> STALE                   never got a final status (found by reconcile)
#   *       -> VOID                    data-cleanup: row is not a real trade (e.g. old mock artefacts)
FINAL_STATUSES = ("CLOSED", "REJECTED", "STALE", "VOID", "CANCELLED")

# Columns added after the original schema. (name, sqlite type, postgres type)
_TRADE_MIGRATIONS = [
    ("mode", "TEXT DEFAULT 'NORMAL'", "VARCHAR(20) DEFAULT 'NORMAL'"),
    ("client_order_id", "TEXT", "VARCHAR(40)"),
    ("ticket", "INTEGER", "BIGINT"),
    ("agent", "TEXT", "VARCHAR(20)"),
    ("close_reason", "TEXT", "VARCHAR(60)"),
    ("close_price", "REAL", "DOUBLE PRECISION"),
    ("close_time", "REAL", "DOUBLE PRECISION"),
    ("reject_reason", "TEXT", "TEXT"),
]


class DBLogger:
    def __init__(self, db_path="data/trading_system.db", pg_config=None):
        self.db_path = db_path
        self.pg_config = pg_config
        self.db_type = "sqlite"
        self._lock = threading.Lock()

        if pg_config:
            try:
                import psycopg2
                psycopg2.connect(**pg_config).close()
                self.db_type = "postgres"
                logger.info("Connected to PostgreSQL.")
            except Exception as e:
                logger.error(f"Failed to connect to PostgreSQL ({e}). Falling back to SQLite.")
        if self.db_type == "sqlite":
            os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
        self.init_db()

    # ------------------------------------------------------------------ plumbing
    def get_connection(self):
        if self.db_type == "postgres":
            import psycopg2
            return psycopg2.connect(**self.pg_config)
        conn = sqlite3.connect(self.db_path, timeout=10)
        return conn

    def _q(self, query):
        return query.replace("?", "%s") if self.db_type == "postgres" else query

    def _execute_query(self, query, params=()):
        try:
            with self._lock, self.get_connection() as conn:
                cur = conn.cursor()
                cur.execute(self._q(query), params)
                last_id = None
                if query.lstrip().upper().startswith("INSERT"):
                    if self.db_type == "postgres":
                        cur.execute("SELECT LASTVAL()")
                        last_id = cur.fetchone()[0]
                    else:
                        last_id = cur.lastrowid
                conn.commit()
                return last_id if last_id is not None else cur.rowcount
        except Exception as e:
            logger.error(f"Query execution error: {e} | Query: {query.strip()[:120]}")
            return None

    def fetch(self, query, params=()):
        try:
            with self._lock, self.get_connection() as conn:
                cur = conn.cursor()
                cur.execute(self._q(query), params)
                return cur.fetchall()
        except Exception as e:
            logger.error(f"Query fetch error: {e} | Query: {query.strip()[:120]}")
            return []

    def init_db(self):
        pg = self.db_type == "postgres"
        pk = "SERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
        real = "DOUBLE PRECISION" if pg else "REAL"
        text = "VARCHAR(100)" if pg else "TEXT"
        tables = [
            f"""CREATE TABLE IF NOT EXISTS trades (id {pk}, symbol {text}, action {text}, volume {real},
                price {real}, sl {real}, tp {real}, pnl {real}, status {text}, timestamp {real})""",
            f"""CREATE TABLE IF NOT EXISTS features (id {pk}, timestamp {real}, symbol {text}, ema20 {real},
                ema50 {real}, ema200 {real}, atr {real}, rsi {real}, adx {real}, macd {real}, spread {real},
                is_consolidating INTEGER)""",
            f"CREATE TABLE IF NOT EXISTS regimes (id {pk}, timestamp {real}, symbol {text}, regime {text})",
            f"CREATE TABLE IF NOT EXISTS errors (id {pk}, timestamp {real}, component {text}, message TEXT)",
        ]
        try:
            with self.get_connection() as conn:
                cur = conn.cursor()
                for sql in tables:
                    cur.execute(sql)
                existing = self._trade_columns(cur)
                for name, sqlite_type, pg_type in _TRADE_MIGRATIONS:
                    if name not in existing:
                        cur.execute(f"ALTER TABLE trades ADD COLUMN {name} {pg_type if pg else sqlite_type}")
                if not pg:
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_trades_coid ON trades(client_order_id)")
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status)")
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_trades_ticket ON trades(ticket)")
                conn.commit()
            logger.info(f"Database ({self.db_type}) initialized.")
        except Exception as e:
            logger.error(f"Failed to initialize DB tables: {e}")

    def _trade_columns(self, cur):
        if self.db_type == "postgres":
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='trades'")
            return {r[0] for r in cur.fetchall()}
        cur.execute("PRAGMA table_info(trades)")
        return {r[1] for r in cur.fetchall()}

    # ------------------------------------------------------------------ trades
    def log_trade(self, symbol, action, volume, price, sl, tp, pnl, status, timestamp=None, mode="NORMAL",
                  client_order_id=None, agent=None, ticket=None):
        return self._execute_query(
            """INSERT INTO trades (symbol, action, volume, price, sl, tp, pnl, status, timestamp, mode,
                                   client_order_id, agent, ticket)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (symbol, action, volume, price, sl, tp, pnl, status, timestamp or time.time(), mode,
             client_order_id, agent, ticket))

    def mark_filled(self, client_order_id, ticket, price, volume, sl, tp):
        return self._execute_query(
            "UPDATE trades SET status='OPEN', ticket=?, price=?, volume=?, sl=?, tp=? "
            "WHERE client_order_id=? AND status='PENDING'",
            (ticket, price, volume, sl, tp, client_order_id))

    def mark_rejected(self, client_order_id, reason):
        return self._execute_query(
            "UPDATE trades SET status='REJECTED', reject_reason=? WHERE client_order_id=? AND status='PENDING'",
            (str(reason)[:500], client_order_id))

    def mark_closed(self, pnl, close_price=None, close_reason=None, client_order_id=None, ticket=None,
                    close_time=None):
        """Close by client_order_id when known, otherwise by broker ticket (survives restarts)."""
        params = (pnl, close_price, close_reason, close_time or time.time())
        base = "UPDATE trades SET status='CLOSED', pnl=?, close_price=?, close_reason=?, close_time=? "
        if client_order_id:
            n = self._execute_query(base + "WHERE client_order_id=? AND status IN ('OPEN','PENDING')",
                                    params + (client_order_id,))
            if n:
                return n
        if ticket:
            return self._execute_query(base + "WHERE ticket=? AND status IN ('OPEN','PENDING')", params + (ticket,))
        return 0

    def update_trade_status_by_id(self, trade_id, status, pnl=None):
        if pnl is not None:
            return self._execute_query("UPDATE trades SET status=?, pnl=? WHERE id=?", (status, pnl, trade_id))
        return self._execute_query("UPDATE trades SET status=? WHERE id=?", (status, trade_id))

    def open_trade_rows(self):
        """Rows the DB believes are open: [(id, client_order_id, ticket, symbol, agent)]"""
        return self.fetch("SELECT id, client_order_id, ticket, symbol, agent FROM trades WHERE status='OPEN'")

    def reconcile(self, live_tickets: set, stale_after_sec: float = 300.0, deals_lookup=None):
        """
        Startup consistency pass:
          * PENDING rows older than `stale_after_sec` never got a final status -> STALE
          * OPEN rows without a ticket are not trackable -> VOID
          * OPEN rows whose ticket is no longer open at the broker -> CLOSED (P&L from deal history if available)
        """
        cutoff = time.time() - stale_after_sec
        stale = self._execute_query("UPDATE trades SET status='STALE' WHERE status='PENDING' AND timestamp < ?",
                                    (cutoff,)) or 0
        void = self._execute_query("UPDATE trades SET status='VOID', close_reason='UNTRACKABLE' "
                                   "WHERE status='OPEN' AND ticket IS NULL") or 0
        closed = 0
        for row_id, coid, ticket, symbol, agent in self.open_trade_rows():
            if ticket in live_tickets:
                continue
            pnl, price = None, None
            if deals_lookup:
                try:
                    pnl, price = deals_lookup(ticket)
                except Exception:
                    pass
            self._execute_query("UPDATE trades SET status='CLOSED', pnl=COALESCE(?, pnl), close_price=?, "
                                "close_reason='CLOSED_WHILE_OFFLINE', close_time=? WHERE id=?",
                                (pnl, price, time.time(), row_id))
            closed += 1
        if stale or void or closed:
            logger.warning(f"DB reconcile: {stale} PENDING->STALE, {void} untrackable OPEN->VOID, "
                           f"{closed} OPEN->CLOSED (closed while bot was offline).")
        return {"stale": stale, "void": void, "closed": closed}

    # ------------------------------------------------------------------ other tables
    def log_features(self, timestamp, symbol, ema20, ema50, ema200, atr, rsi, adx, macd, spread, is_consolidating):
        self._execute_query(
            """INSERT INTO features (timestamp, symbol, ema20, ema50, ema200, atr, rsi, adx, macd, spread,
                                     is_consolidating) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (timestamp, symbol, ema20, ema50, ema200, atr, rsi, adx, macd, spread, int(is_consolidating)))

    def log_regime(self, timestamp, symbol, regime):
        self._execute_query("INSERT INTO regimes (timestamp, symbol, regime) VALUES (?, ?, ?)",
                            (timestamp, symbol, regime))

    def log_error(self, component, message, timestamp=None):
        self._execute_query("INSERT INTO errors (timestamp, component, message) VALUES (?, ?, ?)",
                            (timestamp or time.time(), component, message))
