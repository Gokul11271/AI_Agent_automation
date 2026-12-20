import datetime
import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Optional

from core.market_hours import trading_day

logger = logging.getLogger("mt5_agent_system.state")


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
    spread_median: float = 0.0


def _day_start_ts(day: str) -> float:
    d = datetime.date.fromisoformat(day)
    return datetime.datetime(d.year, d.month, d.day, tzinfo=datetime.timezone.utc).timestamp()


class StateStore:
    """
    Shared in-memory state. Open positions are keyed by broker ticket and always
    come from the broker (live terminal or the mock broker) - never from the DB.
    """

    def __init__(self, db_path: str = "data/trading_system.db", max_daily_loss_pct: float = 3.0):
        self.db_path = db_path
        self.max_daily_loss_pct = max_daily_loss_pct
        self.lock = threading.RLock()
        self.market_states = {}           # symbol -> MarketState
        self.open_positions = {}          # ticket -> position dict
        self.daily_pnl = 0.0              # realized P&L today (account currency, net of costs)
        self.daily_start_balance = 0.0
        self.daily_loss_lockout = False
        self.consecutive_losses = 0
        self.symbol_consecutive_losses = {}
        self.trades_today = {}            # agent -> number of trades opened today
        self.balance = 10000.0
        self.equity = 10000.0
        self.active_regime = MarketRegime.SIDEWAYS
        self.current_day = trading_day()

    # ---------------------------------------------------------------- market data
    def update_market_state(self, symbol: str, state: MarketState):
        self.market_states[symbol] = state
        self.active_regime = state.regime

    def get_market_state(self, symbol: str) -> Optional[MarketState]:
        return self.market_states.get(symbol)

    # ---------------------------------------------------------------- positions
    def positions_snapshot(self) -> list[dict]:
        with self.lock:
            return [dict(p) for p in self.open_positions.values()]

    def get_floating_pnl(self) -> float:
        return sum(float(p.get("pnl", 0.0)) for p in self.positions_snapshot())

    def get_daily_loss_pct(self, include_floating: bool = True) -> float:
        """Positive number = % lost today against the day-start balance."""
        baseline = self.daily_start_balance if self.daily_start_balance > 0 else self.balance
        if baseline <= 0:
            return 0.0
        total = self.daily_pnl + (self.get_floating_pnl() if include_floating else 0.0)
        return (abs(total) / baseline) * 100.0 if total < 0 else 0.0

    # ---------------------------------------------------------------- daily bookkeeping
    def record_closed_trade(self, symbol: str, pnl: float):
        with self.lock:
            self.daily_pnl += pnl
            if pnl < 0:
                self.consecutive_losses += 1
                self.symbol_consecutive_losses[symbol] = self.symbol_consecutive_losses.get(symbol, 0) + 1
            else:
                self.consecutive_losses = 0
                self.symbol_consecutive_losses[symbol] = 0
            baseline = self.daily_start_balance or self.balance
            if baseline > 0 and self.daily_pnl <= -baseline * self.max_daily_loss_pct / 100.0:
                if not self.daily_loss_lockout:
                    logger.critical(f"Daily loss limit hit (${self.daily_pnl:.2f}). New trades locked until next UTC day.")
                self.daily_loss_lockout = True
                self.persist_daily_state()

    def record_trade_opened(self, agent: str):
        with self.lock:
            self.trades_today[agent] = self.trades_today.get(agent, 0) + 1

    def rollover_if_new_day(self, now: datetime.datetime | None = None) -> bool:
        """Reset daily counters when the UTC date changes. Returns True if a rollover happened."""
        today = trading_day(now)
        if today == self.current_day:
            return False
        with self.lock:
            prev = self.current_day
            self.current_day = today
            self.daily_pnl = 0.0
            self.daily_loss_lockout = False
            self.daily_start_balance = self.balance
            self.trades_today = {}
            self.persist_daily_state()
        logger.info(f"New trading day {today} (was {prev}). Daily P&L, lockout and trade counts reset. "
                    f"Day-start balance ${self.balance:,.2f}.")
        return True

    def ensure_day_start(self):
        """Called after every broker balance refresh: fixes the day baseline if it was never set."""
        if self.daily_start_balance <= 0 and self.balance > 0:
            self.daily_start_balance = self.balance
            self.persist_daily_state()
            logger.info(f"Day-start balance set from broker: ${self.balance:,.2f}")

    def reset_circuit_breaker(self):
        with self.lock:
            self.consecutive_losses = 0
            self.symbol_consecutive_losses.clear()
            self.daily_loss_lockout = False
            self.persist_daily_state()

    # ---------------------------------------------------------------- persistence
    def _connect(self):
        os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.execute("""CREATE TABLE IF NOT EXISTS daily_state (
                            date_str TEXT PRIMARY KEY, start_balance REAL, lockout INTEGER)""")
        return conn

    def persist_daily_state(self):
        try:
            with self._connect() as conn:
                conn.execute("INSERT OR REPLACE INTO daily_state VALUES (?, ?, ?)",
                             (self.current_day, self.daily_start_balance, 1 if self.daily_loss_lockout else 0))
        except Exception as e:
            logger.error(f"persist_daily_state failed: {e}")

    def recover_state(self, mt5_client=None, magic_to_agent: dict | None = None):
        """
        Rebuild state at startup:
          * balance + open positions from the broker (source of truth)
          * today's baseline / lockout / realized P&L / trade counts / loss streaks from the DB
        """
        magic_to_agent = magic_to_agent or {}
        broker_balance = False
        if mt5_client is not None:
            acc = mt5_client.get_account_info()
            if acc and "balance" in acc:
                broker_balance = True
                self.balance = float(acc["balance"])
                self.equity = float(acc.get("equity", self.balance))
            positions = mt5_client.get_positions()
            if positions is not None:
                with self.lock:
                    self.open_positions.clear()
                    for p in positions:
                        if magic_to_agent and p.get("magic") not in magic_to_agent:
                            continue  # not ours (manual trades or other EAs)
                        self.open_positions[p["ticket"]] = position_from_broker(p, magic_to_agent)

        self.current_day = trading_day()
        day_start = _day_start_ts(self.current_day)
        try:
            with self._connect() as conn:
                row = conn.execute("SELECT start_balance, lockout FROM daily_state WHERE date_str = ?",
                                   (self.current_day,)).fetchone()
                if row and row[0]:
                    self.daily_start_balance = float(row[0])
                    self.daily_loss_lockout = bool(row[1])
                elif broker_balance:
                    self.daily_start_balance = self.balance
                    self.persist_daily_state()
                # else: leave 0 - set from the first real broker balance (see ensure_day_start)

                if _has_table(conn, "trades"):
                    cols = _columns(conn, "trades")
                    val = conn.execute("SELECT SUM(pnl) FROM trades WHERE status='CLOSED' AND timestamp >= ?",
                                       (day_start,)).fetchone()[0]
                    self.daily_pnl = float(val or 0.0)
                    if "agent" in cols:
                        for agent, n in conn.execute(
                                "SELECT agent, COUNT(*) FROM trades WHERE status IN ('OPEN','CLOSED') "
                                "AND timestamp >= ? AND agent IS NOT NULL GROUP BY agent", (day_start,)):
                            self.trades_today[agent] = int(n)
                    # loss streaks (most recent closed trades first)
                    streak, done = 0, False
                    for (pnl,) in conn.execute("SELECT pnl FROM trades WHERE status='CLOSED' ORDER BY id DESC LIMIT 20"):
                        if done:
                            break
                        if pnl is not None and pnl < 0:
                            streak += 1
                        else:
                            done = True
                    self.consecutive_losses = streak
        except Exception as e:
            logger.error(f"recover_state DB read failed: {e}")
        logger.info(f"State recovered: balance ${self.balance:,.2f}, day-start ${self.daily_start_balance:,.2f}, "
                    f"realized today ${self.daily_pnl:.2f}, lockout={self.daily_loss_lockout}, "
                    f"open positions={len(self.open_positions)}, trades today={self.trades_today}")


def position_from_broker(p: dict, magic_to_agent: dict | None = None) -> dict:
    """Normalise an MT5 position dict into the shape the agents use."""
    magic = p.get("magic")
    return {
        "ticket": p.get("ticket"),
        "symbol": p.get("symbol"),
        "action": "BUY" if p.get("type") == 0 else "SELL",
        "volume": float(p.get("volume", 0.0)),
        "price": float(p.get("price_open", 0.0)),
        "price_current": float(p.get("price_current", p.get("price_open", 0.0)) or 0.0),
        "sl": float(p.get("sl", 0.0) or 0.0),
        "tp": float(p.get("tp", 0.0) or 0.0),
        "profit": float(p.get("profit", 0.0)),
        "swap": float(p.get("swap", 0.0)),
        "pnl": float(p.get("profit", 0.0)) + float(p.get("swap", 0.0)),
        "magic": magic,
        "agent": (magic_to_agent or {}).get(magic),
        "opened_at": float(p.get("time", time.time())),
        "comment": p.get("comment", ""),
        "status": "OPEN",
    }


def _has_table(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _columns(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
