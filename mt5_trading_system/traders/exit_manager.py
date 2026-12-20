"""
Exit management shared by both trading agents. Runs once per second (ExecutionAgent sync loop).

progress = how far price has travelled from entry toward the take-profit:
    0.0 at entry, 1.0 at TP (= the "100%" win), negative when the trade is losing.

Rules (thresholds per agent in config/traders.yaml -> exit):
  1. Take-profit and stop-loss always sit at the broker, so a crash or disconnect never
     leaves a trade unprotected.
  2. PROFIT LOCK: once peak progress >= arm_at_progress (50%), the trade may no longer give
     back more than: lock = max(lock_floor_progress (30%), peak - trail_gap_progress (40%)).
     If progress falls to the lock the trade is closed (close_reason PROFIT_LOCK).
     The broker SL is ratcheted to the lock level too, so it is enforced even if the bot is offline.
  3. BREAK-EVEN: at breakeven_at_progress (60%) the broker SL moves to entry + costs.
  4. FAST CUT (ACTIVE agent only): close a losing trade early when
       - the market regime flips against it (long in DOWNTREND / short in UPTREND), or
       - it has been >= fast_cut_loss_progress of the way to its SL for fast_cut_bars M5 bars
         while momentum (MACD histogram) still points against it.
  5. WEEKEND: agents with flatten_before_weekend close everything at Friday's flatten time.
"""
import logging
import time

from core.state import MarketRegime
from utils.mt5_client import C

logger = logging.getLogger("mt5_agent_system.exit_manager")

DEFAULT_EXIT = {
    "arm_at_progress": 0.50,
    "lock_floor_progress": 0.30,
    "trail_gap_progress": 0.40,
    "breakeven_at_progress": 0.60,
    "fast_cut": False,
    "regime_flip": "off",          # off | m5 (M5 regime turns against) | h1 (H1 trend turns against)
    "fast_cut_loss_progress": 0.50,
    "fast_cut_bars": 3,
}


def lock_level(peak: float, cfg: dict) -> float | None:
    """Progress level the trade is no longer allowed to fall below (None = not armed yet)."""
    if peak < cfg["arm_at_progress"]:
        return None
    return max(cfg["lock_floor_progress"], peak - cfg["trail_gap_progress"])


def progress_of(pos: dict, price: float) -> float | None:
    entry, tp = float(pos["price"]), float(pos.get("tp") or 0.0)
    if not tp or tp == entry:
        return None
    return (price - entry) / (tp - entry)  # sign works for both BUY (tp>entry) and SELL (tp<entry)


def adverse_of(pos: dict, price: float) -> float:
    """0 at entry, 1.0 at the ORIGINAL stop-loss."""
    entry = float(pos["price"])
    sl = float(pos.get("initial_sl") or pos.get("sl") or 0.0)
    if not sl or sl == entry:
        return 0.0
    return max(0.0, (entry - price) / (entry - sl))


def price_at_progress(pos: dict, progress: float) -> float:
    entry, tp = float(pos["price"]), float(pos["tp"])
    return entry + progress * (tp - entry)


class ExitManager:
    def __init__(self, state_store, mt5_client, executor, trader_cfgs: dict, market_hours,
                 commission_per_lot_rt: float = 32.20, clock=time.time, h1_trend=None):
        self.state = state_store
        self.mt5 = mt5_client
        self.executor = executor            # needs close_position(ticket, reason)
        self.market_hours = market_hours
        self.commission_per_lot_rt = commission_per_lot_rt
        self.clock = clock
        self.h1_trend = h1_trend            # optional callable(symbol) -> "UP" | "DOWN" | None
        self.cfg = {}
        for agent, tcfg in (trader_cfgs or {}).items():
            c = dict(DEFAULT_EXIT)
            c.update((tcfg or {}).get("exit", {}) or {})
            c["flatten_before_weekend"] = bool((tcfg or {}).get("flatten_before_weekend", False))
            self.cfg[agent] = c
        self.track = {}                     # ticket -> {"peak", "be_done", "adverse_bars", "last_bar", "sl_progress"}

    def manage(self):
        positions = self.state.positions_snapshot()
        live = {p["ticket"] for p in positions}
        for t in list(self.track):
            if t not in live:
                del self.track[t]
        flatten = self.market_hours.should_flatten() if self.market_hours else False
        for pos in positions:
            cfg = self.cfg.get(pos.get("agent"))
            if cfg is None:
                continue
            try:
                if flatten and cfg["flatten_before_weekend"]:
                    self._close(pos, "WEEKEND_FLATTEN")
                    continue
                self.evaluate(pos, cfg)
            except Exception as e:
                logger.error(f"Exit evaluation failed for {pos.get('ticket')}: {e}", exc_info=True)

    # ---------------------------------------------------------------- core logic (pure where possible)
    def evaluate(self, pos: dict, cfg: dict) -> str | None:
        """Apply exit rules to one position. Returns the close reason if it was closed."""
        price = float(pos.get("price_current") or pos["price"])
        progress = progress_of(pos, price)
        if progress is None:
            return None
        tr = self.track.setdefault(pos["ticket"], {"peak": 0.0, "adverse_bars": 0,
                                                    "last_bar": None, "sl_progress": None})
        tr["peak"] = max(tr["peak"], progress)

        # 2. profit lock (soft close)
        lock = lock_level(tr["peak"], cfg)
        if lock is not None and progress <= lock:
            return self._close(pos, f"PROFIT_LOCK peak {tr['peak']:.0%} lock {lock:.0%}")

        # 3. ratchet broker SL to break-even / lock level
        desired = None
        if tr["peak"] >= cfg["breakeven_at_progress"]:
            desired = self._cost_progress(pos)
        if lock is not None:
            desired = lock if desired is None else max(desired, lock)
        if desired is not None and (tr["sl_progress"] is None or desired > tr["sl_progress"] + 0.05):
            self._move_sl(pos, desired, price, tr)

        # 4. early loss cuts (only while losing)
        if progress < 0:
            reason = self._regime_flip_reason(pos, cfg)
            if not reason and cfg.get("fast_cut"):
                reason = self._fast_cut_reason(pos, price, cfg, tr)
            if reason:
                return self._close(pos, reason)
        return None

    def _regime_flip_reason(self, pos, cfg):
        mode = str(cfg.get("regime_flip", "off")).lower()
        if mode == "m5":
            ms = self.state.get_market_state(pos["symbol"])
            against = MarketRegime.DOWNTREND if pos["action"] == "BUY" else MarketRegime.UPTREND
            if ms is not None and ms.regime == against:
                return f"REGIME_FLIP to {ms.regime.name}"
        elif mode == "h1" and self.h1_trend is not None:
            trend = self.h1_trend(pos["symbol"])
            if trend == ("DOWN" if pos["action"] == "BUY" else "UP"):
                return f"REGIME_FLIP H1 {trend}"
        return None

    def _fast_cut_reason(self, pos, price, cfg, tr):
        ms = self.state.get_market_state(pos["symbol"])
        if ms is None:
            return None
        bar_time = ms.ohlc[-1]["time"] if ms.ohlc else None
        if bar_time is not None and bar_time != tr["last_bar"]:
            tr["last_bar"] = bar_time
            momentum_against = (ms.macd_hist < 0) if pos["action"] == "BUY" else (ms.macd_hist > 0)
            if adverse_of(pos, price) >= cfg["fast_cut_loss_progress"] and momentum_against:
                tr["adverse_bars"] += 1
            else:
                tr["adverse_bars"] = 0
        if tr["adverse_bars"] >= cfg["fast_cut_bars"]:
            return f"FAST_CUT {tr['adverse_bars']} bars at {adverse_of(pos, price):.0%} of stop"
        return None

    # ---------------------------------------------------------------- helpers
    def _cost_progress(self, pos) -> float:
        """Progress level that covers round-trip commission (true break-even)."""
        tp_money = self.mt5.calc_profit(pos["action"], pos["symbol"], pos["volume"], pos["price"], pos["tp"])
        if not tp_money or tp_money <= 0:
            return 0.05
        cost = self.commission_per_lot_rt * float(pos["volume"])
        return min(0.25, max(0.02, cost / tp_money + 0.02))

    def _move_sl(self, pos, sl_progress, price, tr):
        new_sl = price_at_progress(pos, sl_progress)
        info = self.mt5.get_symbol_info(pos["symbol"])
        digits = int(getattr(info, "digits", 5)) if info else 5
        point = float(getattr(info, "point", 0.00001)) if info else 0.00001
        min_dist = max(float(getattr(info, "trade_stops_level", 0) or 0) * point, 10 * point) if info else 0.0
        new_sl = round(new_sl, digits)
        buy = pos["action"] == "BUY"
        cur_sl = float(pos.get("sl") or 0.0)
        improves = (new_sl > cur_sl) if buy else (cur_sl == 0.0 or new_sl < cur_sl)
        far_enough = (price - new_sl >= min_dist) if buy else (new_sl - price >= min_dist)
        if not improves or not far_enough:
            return
        res = self.mt5.modify_sl_tp(pos["ticket"], new_sl, pos["tp"])
        if res is not None and getattr(res, "retcode", None) == C.TRADE_RETCODE_DONE:
            tr["sl_progress"] = sl_progress
            with self.state.lock:  # keep our copy in step so the close is labelled correctly
                live = self.state.open_positions.get(pos["ticket"])
                if live is not None:
                    live["sl"] = new_sl
                    live["locked_progress"] = sl_progress
            logger.info(f"[{pos['symbol']}] [{pos.get('agent')}] Ticket {pos['ticket']} broker SL -> {new_sl} "
                        f"({sl_progress:.0%} of target locked)")
        else:
            logger.warning(f"[{pos['symbol']}] SL modify failed for {pos['ticket']}: {getattr(res, 'comment', res)}")

    def _close(self, pos, reason):
        logger.info(f"[{pos['symbol']}] [{pos.get('agent')}] Closing ticket {pos['ticket']}: {reason}")
        self.executor.close_position(pos["ticket"], reason)
        self.track.pop(pos["ticket"], None)
        return reason
