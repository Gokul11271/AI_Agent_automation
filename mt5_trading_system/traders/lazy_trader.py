"""
LAZY agent: at most one carefully chosen trade per day, then it sleeps.

Once per closed M5 bar (inside its time window) it scores every symbol 0-100 and takes the
single best setup scoring >= min_score. A setup must pass all gates:

  1. H1 trend     : EMA50 vs EMA200 aligned with price, H1 ADX >= h1_adx_min
  2. H1 pullback  : within the last `pullback_lookback_h1` H1 bars price dipped into the
                    EMA20-EMA50 value zone without breaking far through EMA50
  3. M5 trigger   : M5 RSI crossed back through 50 in the trend direction during the last
                    2 closed bars AND the last closed M5 candle closed beyond the prior bar's
                    high (long) / low (short)
  4. Conditions   : allowed session, spread <= max_spread_ratio x its median, regime not frozen
  5. Room         : any H1 swing high/low in the way must be at least half-way to TP
                    (the profit lock arms at 50%, so reaching it still banks profit)

SL sits beyond the pullback extreme (>= sl_atr_min x H1 ATR); TP = tp_r_multiple x SL.
No strategy wins every trade - the edge comes from selectivity and winners being
2x the size of losers, with the profit lock protecting trades that go part-way.
"""
import datetime as dt
import logging
import time

from core.market_hours import trading_day
from traders.base import Trader
from utils.indicators import to_frame, add_indicators
from utils.mt5_client import C

logger = logging.getLogger("mt5_agent_system.lazy_trader")

UTC = dt.timezone.utc


def _hhmm(s: str) -> int:
    h, m = (int(x) for x in s.split(":"))
    return h * 60 + m


class LazyTrader(Trader):
    name = "LAZY"

    def __init__(self, cfg, state_store, mt5_client=None, h1_provider=None, clock=time.time):
        super().__init__(cfg, state_store)
        self.mt5 = mt5_client
        self.clock = clock
        self.h1_provider = h1_provider or self._fetch_h1
        self.max_per_day = int(self.cfg.get("max_trades_per_day", 1))
        self.window = (_hhmm(self.cfg.get("window_start_utc", "10:00")), _hhmm(self.cfg.get("window_end_utc", "17:00")))
        self.sessions = set(self.cfg.get("sessions", ["LONDON", "LONDON_NY_OVERLAP"]))
        self.min_score = float(self.cfg.get("min_score", 70))
        self.adx_min = float(self.cfg.get("h1_adx_min", 25))
        self.lookback = int(self.cfg.get("pullback_lookback_h1", 3))
        self.max_spread_ratio = float(self.cfg.get("max_spread_ratio", 1.2))
        self.sl_atr_min = float(self.cfg.get("sl_atr_min", 1.0))
        self.tp_r = float(self.cfg.get("tp_r_multiple", 2.0))
        self.max_attempts_per_day = 3

        self._h1_cache = {}             # symbol -> (hour bucket, candles)
        self._last_scan_bar = None
        self._pick = None               # dict(symbol, bar, intent, emitted)
        self._attempts = {}             # day -> attempts
        self.last_scan = {"time": None, "status": "waiting", "candidates": []}

    # ---------------------------------------------------------------- data
    def _fetch_h1(self, symbol):
        if self.mt5 is None:
            return None
        bucket = int(self.clock() // 3600)
        cached = self._h1_cache.get(symbol)
        if cached and cached[0] == bucket:
            return cached[1]
        rates = self.mt5.copy_rates(symbol, C.TIMEFRAME_H1, 0, 300)
        if rates is None or len(rates) == 0:
            return None
        candles = [{"time": int(r["time"]), "open": float(r["open"]), "high": float(r["high"]),
                    "low": float(r["low"]), "close": float(r["close"])} for r in rates]
        self._h1_cache[symbol] = (bucket, candles)
        return candles

    # ---------------------------------------------------------------- gating
    def sleeping_reason(self) -> str | None:
        now = dt.datetime.fromtimestamp(self.clock(), tz=UTC)
        day = trading_day(now)
        if self.state.trades_today.get(self.name, 0) >= self.max_per_day:
            return f"done for today ({self.max_per_day} trade/day limit reached)"
        if self._attempts.get(day, 0) >= self.max_attempts_per_day:
            return "too many rejected attempts today"
        if self.open_positions():
            return "managing today's position"
        minute = now.hour * 60 + now.minute
        if not (self.window[0] <= minute < self.window[1]):
            return f"outside window {self.cfg.get('window_start_utc')}-{self.cfg.get('window_end_utc')} UTC"
        return None

    # ---------------------------------------------------------------- entry point
    def analyze(self, market_state):
        reason = self.sleeping_reason()
        if reason:
            self.last_scan["status"] = f"sleeping: {reason}"
            return None
        if not market_state.ohlc:
            return None
        bar = market_state.ohlc[-1]["time"]

        # Scan once per bar, after every symbol has rolled into that bar.
        if bar != self._last_scan_bar and self._all_symbols_at(bar):
            self._last_scan_bar = bar
            self._scan(bar)

        pick = self._pick
        if pick and not pick["emitted"] and pick["symbol"] == market_state.symbol and pick["bar"] == bar:
            pick["emitted"] = True
            day = trading_day(dt.datetime.fromtimestamp(self.clock(), tz=UTC))
            self._attempts[day] = self._attempts.get(day, 0) + 1
            intent = dict(pick["intent"])
            intent["price"] = market_state.current_price
            sl_dist, tp_dist = pick["sl_dist"], pick["sl_dist"] * self.tp_r
            if intent["action"] == "BUY":
                intent["sl"], intent["tp"] = intent["price"] - sl_dist, intent["price"] + tp_dist
            else:
                intent["sl"], intent["tp"] = intent["price"] + sl_dist, intent["price"] - tp_dist
            intent["spread"] = market_state.spread
            intent["price_time"] = market_state.timestamp
            logger.info(f"[LAZY] Taking today's setup: {intent['symbol']} {intent['action']} score {pick['score']:.0f} "
                        f"({', '.join(pick['notes'])})")
            return self.tag(intent)
        return None

    def _all_symbols_at(self, bar) -> bool:
        # Only wait for symbols that are actually streaming (a halted symbol must not block the scan).
        fresh_after = self.clock() - 120.0
        states = [s for s in self.state.market_states.values() if s.timestamp >= fresh_after]
        return bool(states) and all(s.ohlc and s.ohlc[-1]["time"] >= bar for s in states)

    def _scan(self, bar):
        results = []
        for symbol in list(self.state.market_states):
            try:
                results.append(self.evaluate(symbol))
            except Exception as e:
                results.append({"symbol": symbol, "score": 0, "ok": False, "notes": [f"error: {e}"]})
        results.sort(key=lambda r: r.get("score", 0), reverse=True)
        best = next((r for r in results if r["ok"] and r["score"] >= self.min_score), None)
        self.last_scan = {
            "time": self.clock(), "status": "setup found" if best else "no qualifying setup this bar",
            "candidates": [{k: r.get(k) for k in ("symbol", "side", "score", "ok", "notes")} for r in results[:8]],
        }
        self._pick = None
        if best:
            self._pick = {"symbol": best["symbol"], "bar": bar, "intent": best["intent"], "score": best["score"],
                          "sl_dist": best["sl_dist"], "notes": best["notes"], "emitted": False}

    # ---------------------------------------------------------------- setup scoring
    def evaluate(self, symbol) -> dict:
        res = {"symbol": symbol, "side": None, "score": 0.0, "ok": False, "notes": []}
        ms = self.state.get_market_state(symbol)
        if ms is None:
            res["notes"].append("no market data")
            return res
        blocked = self.can_trade(ms)
        if blocked:
            res["notes"].append(blocked)
            return res
        if ms.session not in self.sessions:
            res["notes"].append(f"session {ms.session}")
            return res
        if ms.spread_median > 0 and ms.spread > self.max_spread_ratio * ms.spread_median:
            res["notes"].append("spread wide")
            return res

        h1_raw = self.h1_provider(symbol)
        if not h1_raw or len(h1_raw) < 220:
            res["notes"].append("not enough H1 history")
            return res
        h1 = add_indicators(to_frame(h1_raw[:-1]))  # closed H1 bars only
        last = h1.iloc[-1]
        atr = float(last["atr"])
        if atr <= 0:
            return res

        bull = last["ema50"] > last["ema200"] and last["close"] > last["ema200"]
        bear = last["ema50"] < last["ema200"] and last["close"] < last["ema200"]
        if not (bull or bear):
            res["notes"].append("no H1 trend")
            return res
        side = "BUY" if bull else "SELL"
        res["side"] = side
        adx = float(last["adx"])
        if adx < self.adx_min:
            res["notes"].append(f"H1 ADX {adx:.0f} < {self.adx_min:.0f}")
            return res

        recent = h1.iloc[-self.lookback:]
        if bull:
            touched = ((recent["low"] <= recent["ema20"]) & (recent["low"] >= recent["ema50"] - 0.5 * recent["atr"])).any()
        else:
            touched = ((recent["high"] >= recent["ema20"]) & (recent["high"] <= recent["ema50"] + 0.5 * recent["atr"])).any()
        if not touched:
            res["notes"].append("no pullback to H1 EMA20-50 zone")
            return res

        m5_closed = ms.ohlc[:-1]
        if len(m5_closed) < 40:
            res["notes"].append("not enough M5 bars")
            return res
        m5 = add_indicators(to_frame(m5_closed[-200:]))
        rsi = m5["rsi"].values
        c, prev = m5.iloc[-1], m5.iloc[-2]
        if bull:
            rsi_cross = rsi[-1] > 50 and min(rsi[-3], rsi[-2]) <= 50
            candle_ok = c["close"] > prev["high"] and c["close"] > c["open"]
        else:
            rsi_cross = rsi[-1] < 50 and max(rsi[-3], rsi[-2]) >= 50
            candle_ok = c["close"] < prev["low"] and c["close"] < c["open"]
        if not rsi_cross:
            res["notes"].append("M5 RSI has not resumed through 50")
            return res
        if not candle_ok:
            res["notes"].append("no M5 confirmation candle")
            return res

        entry = float(ms.current_price)
        if bull:
            swing = float(recent["low"].min()) - 0.2 * atr
            sl_dist = max(entry - swing, self.sl_atr_min * atr)
        else:
            swing = float(recent["high"].max()) + 0.2 * atr
            sl_dist = max(swing - entry, self.sl_atr_min * atr)
        if sl_dist > 3.0 * atr:
            res["notes"].append("stop would be wider than 3 H1 ATR")
            return res
        tp_dist = sl_dist * self.tp_r

        window = h1.iloc[-50:]
        if bull:
            obstacle = float(window["high"].max())
            room = 1.0 if obstacle <= entry or obstacle >= entry + tp_dist else (obstacle - entry) / tp_dist
        else:
            obstacle = float(window["low"].min())
            room = 1.0 if obstacle >= entry or obstacle <= entry - tp_dist else (entry - obstacle) / tp_dist
        if room < 0.5:
            res["notes"].append(f"H1 swing {'high' if bull else 'low'} blocks the path ({room:.0%} of TP)")
            return res

        # ---- score (0-100)
        adx_prev = float(h1["adx"].iloc[-4])
        stacked = (last["ema20"] > last["ema50"] > last["ema200"]) if bull else (last["ema20"] < last["ema50"] < last["ema200"])
        body = abs(c["close"] - c["open"])
        m5_atr = float(c["atr"]) or body or 1e-9
        h1_rsi = float(last["rsi"])
        score = 0.0
        score += max(0.0, min(25.0, (adx - 20.0) / 20.0 * 25.0))
        score += 10.0 if adx > adx_prev else 0.0
        score += 15.0 if stacked else 5.0
        score += 15.0                                            # pullback gate passed
        score += min(15.0, body / m5_atr * 15.0)
        score += 5.0 if (rsi[-1] < 70 if bull else rsi[-1] > 30) else 0.0
        score += 5.0 if (40 <= h1_rsi <= 65 if bull else 35 <= h1_rsi <= 60) else 0.0
        score += 10.0 * min(1.0, room)
        notes = [f"H1 ADX {adx:.0f}{'↑' if adx > adx_prev else ''}", "EMAs stacked" if stacked else "EMAs partial",
                 f"room {min(1.0, room):.0%}", f"SL {sl_dist / atr:.1f} ATR"]

        res.update({
            "ok": True, "score": round(score, 1), "notes": notes, "sl_dist": sl_dist,
            "intent": {"symbol": symbol, "action": side, "volume": 0.01, "price": entry,
                       "sl": entry - sl_dist if bull else entry + sl_dist,
                       "tp": entry + tp_dist if bull else entry - tp_dist,
                       "spread": ms.spread, "atr": atr, "pattern": "LAZY_PULLBACK", "score": round(score, 1),
                       "regime": ms.regime.name},
        })
        return res
