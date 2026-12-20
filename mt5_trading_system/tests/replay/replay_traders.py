"""
Historical replay of BOTH trading agents through the real pipeline:

    FeatureAgent -> RegimeAgent -> StrategyAgent(ACTIVE, LAZY) -> RiskAgent -> ExecutionAgent -> ExitManager

using M5 + H1 history pulled (read-only) from the MT5 terminal, a simulated clock, and a
simulated broker that:
  * fills market orders at the bar open +/- the bar's recorded spread
  * checks SL/TP against each bar's high/low (if both are touched in one bar, SL is assumed first)
  * charges the configured round-trip commission

    python tests/replay/replay_traders.py --days 60
    python tests/replay/replay_traders.py --days 30 --symbols EURUSD_ XAUUSD_ --agents LAZY

Prints per-agent win rate, average win/loss, expectancy, profit factor, max drawdown and exit
reasons, and writes data/replay/replay_<timestamp>.json.
"""
import argparse
import bisect
import datetime as dt
import json
import logging
import os
import sys
import time
from collections import defaultdict
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

import yaml  # noqa: E402

from agents.execution_agent import ExecutionAgent  # noqa: E402
from agents.feature_agent import FeatureAgent  # noqa: E402
from agents.regime_agent import RegimeAgent  # noqa: E402
from agents.risk_agent import RiskAgent  # noqa: E402
from agents.strategy_agent import StrategyAgent  # noqa: E402
from core.control import TradingControl  # noqa: E402
from core.event_bus import EventBus, Event, EventType  # noqa: E402
from core.market_hours import MarketHours  # noqa: E402
from core.state import StateStore  # noqa: E402
from traders.active_trader import ActiveTrader  # noqa: E402
from traders.exit_manager import ExitManager  # noqa: E402
from traders.h1_trend import H1Trend  # noqa: E402
from traders.lazy_trader import LazyTrader  # noqa: E402
from utils.mt5_client import _MockBroker, C  # noqa: E402

UTC = dt.timezone.utc
M5, H1 = 300, 3600
log = logging.getLogger("replay")


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class ReplayBroker(_MockBroker):
    """Mock broker whose prices come from historical bars instead of a random walk."""

    def __init__(self, specs, commission_per_lot_rt, balance):
        super().__init__(commission_per_lot_rt=commission_per_lot_rt, seed=0)
        self._specs = specs
        self.balance = balance
        self.spread_px = {}

    def spec(self, symbol):
        return self._specs[symbol]

    def set_price(self, symbol, price, spread_px):
        self.prices[symbol] = price
        self.spread_px[symbol] = spread_px
        for p in self.positions.values():
            if p["symbol"] == symbol:
                px = price if p["type"] == C.ORDER_TYPE_BUY else price + spread_px
                p["price_current"] = px
                p["profit"] = round(self._profit(symbol, p["type"], p["volume"], p["price_open"], px), 2)

    def tick(self, symbol):
        bid = self.prices[symbol]
        return SimpleNamespace(bid=bid, ask=bid + self.spread_px.get(symbol, 0.0), last=0.0, time=0)

    def process_bar(self, symbol, bar, spread_px):
        """Check stops against a completed bar. Bid prices; asks are bid + spread."""
        for ticket, p in list(self.positions.items()):
            if p["symbol"] != symbol:
                continue
            if p["type"] == C.ORDER_TYPE_BUY:
                hit_sl = p["sl"] and bar["low"] <= p["sl"]
                hit_tp = p["tp"] and bar["high"] >= p["tp"]
            else:
                hit_sl = p["sl"] and bar["high"] + spread_px >= p["sl"]
                hit_tp = p["tp"] and bar["low"] + spread_px <= p["tp"]
            if hit_sl:
                self._close(ticket, p["sl"], "sl")
            elif hit_tp:
                self._close(ticket, p["tp"], "tp")


class ReplayClient:
    """MT5Client-compatible facade over ReplayBroker (mock_mode=True so RiskAgent uses intent time)."""
    mock_mode = True
    mode = "replay"

    def __init__(self, broker, infos):
        self.b, self.infos = broker, infos

    def is_ready(self):
        return True

    def get_symbol_info(self, s):
        return self.infos[s]

    def get_tick(self, s):
        return self.b.tick(s)

    def get_filling_mode(self, s):
        return 0

    def order_check(self, r):
        return None

    def order_send(self, r):
        return self.b.order_send(r)

    def last_error(self):
        return None

    def get_positions(self, symbol=None, magic=None):
        return [dict(p) for p in self.b.positions.values()
                if (symbol is None or p["symbol"] == symbol) and (magic is None or p["magic"] == magic)]

    def get_account_info(self):
        return self.b.account()

    def get_position_deals(self, ticket):
        return list(self.b.deals.get(ticket, []))

    def calc_profit(self, action, symbol, volume, a, b):
        return self.b._profit(symbol, C.ORDER_TYPE_BUY if action == "BUY" else C.ORDER_TYPE_SELL, volume, a, b)

    def modify_sl_tp(self, ticket, sl, tp):
        return self.b.order_send({"action": C.TRADE_ACTION_SLTP, "position": ticket, "sl": sl, "tp": tp})

    def close_position(self, ticket, deviation=10, comment=None):
        p = self.b.positions.get(ticket)
        if not p:
            return None
        t = self.b.tick(p["symbol"])
        return self.b.order_send({"action": C.TRADE_ACTION_DEAL, "position": ticket,
                                  "price": t.bid if p["type"] == C.ORDER_TYPE_BUY else t.ask})

    def cancel_all_pending(self, symbol=None, magic=None):
        return []


def load_history(symbols, days):
    import MetaTrader5 as mt5
    if not mt5.initialize():
        raise SystemExit(f"MT5 initialize failed: {mt5.last_error()}")
    end = dt.datetime.now(tz=UTC)
    start = end - dt.timedelta(days=days)
    data, specs, infos = {}, {}, {}
    # MT5 bar times are broker SERVER time; convert to true UTC so sessions/windows/market hours line up.
    tick = mt5.symbol_info_tick(symbols[0])
    offset = int(round((tick.time - time.time()) / 1800.0) * 1800) if tick else 0
    print(f"  broker server time = UTC{offset / 3600:+.1f}h (bar times shifted to UTC)")
    for s in symbols:
        mt5.symbol_select(s, True)
        info = mt5.symbol_info(s)
        m5 = mt5.copy_rates_range(s, mt5.TIMEFRAME_M5, start - dt.timedelta(days=3), end)
        h1 = mt5.copy_rates_range(s, mt5.TIMEFRAME_H1, start - dt.timedelta(days=20), end)
        if info is None or m5 is None or h1 is None or len(m5) < 400 or len(h1) < 250:
            print(f"  skip {s}: insufficient history")
            continue
        conv = lambda rates: [{"time": int(r["time"]) - offset, "open": float(r["open"]), "high": float(r["high"]),
                               "low": float(r["low"]), "close": float(r["close"]), "spread": int(r["spread"])}
                              for r in rates]
        data[s] = {"m5": conv(m5), "h1": conv(h1)}
        specs[s] = dict(price=float(m5[-1]["close"]), digits=info.digits, tick_size=info.trade_tick_size,
                        tick_value=info.trade_tick_value, contract=info.trade_contract_size,
                        spread=info.spread * info.point)
        infos[s] = SimpleNamespace(digits=info.digits, point=info.point, trade_tick_size=info.trade_tick_size,
                                   trade_tick_value=info.trade_tick_value, trade_contract_size=info.trade_contract_size,
                                   volume_min=info.volume_min, volume_max=info.volume_max, volume_step=info.volume_step,
                                   trade_mode=4, trade_stops_level=info.trade_stops_level, filling_mode=1)
        print(f"  {s}: {len(m5)} M5 bars, {len(h1)} H1 bars")
    mt5.shutdown()
    return data, specs, infos, start.timestamp()


def summarize(closed, start_balance, days):
    out = {}
    by_agent = defaultdict(list)
    for c in closed:
        by_agent[c["agent"]].append(c)
    for agent, rows in by_agent.items():
        pnl = [r["pnl"] for r in rows]
        wins = [p for p in pnl if p > 0]
        losses = [p for p in pnl if p <= 0]
        eq, peak, mdd = 0.0, 0.0, 0.0
        for p in pnl:
            eq += p
            peak = max(peak, eq)
            mdd = max(mdd, peak - eq)
        reasons = defaultdict(lambda: [0, 0.0])
        for r in rows:
            key = (r["reason"] or "?").split(" ")[0]
            reasons[key][0] += 1
            reasons[key][1] += r["pnl"]
        syms = defaultdict(lambda: [0, 0.0])
        for r in rows:
            syms[r["symbol"]][0] += 1
            syms[r["symbol"]][1] += r["pnl"]
        out[agent] = {
            "trades": len(rows), "net_pnl": round(sum(pnl), 2),
            "win_rate_pct": round(100 * len(wins) / len(rows), 1) if rows else 0,
            "avg_win": round(sum(wins) / len(wins), 2) if wins else 0,
            "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0,
            "expectancy": round(sum(pnl) / len(rows), 2) if rows else 0,
            "profit_factor": round(sum(wins) / abs(sum(losses)), 2) if losses and sum(losses) else None,
            "max_drawdown": round(mdd, 2), "max_drawdown_pct": round(100 * mdd / start_balance, 2),
            "trades_per_day": round(len(rows) / max(days * 5 / 7, 1), 2),
            "exit_reasons": {k: {"n": v[0], "pnl": round(v[1], 2)} for k, v in sorted(reasons.items())},
            "by_symbol": {k: {"n": v[0], "pnl": round(v[1], 2)} for k, v in sorted(syms.items(), key=lambda kv: kv[1][1])},
        }
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=60)
    ap.add_argument("--symbols", nargs="*")
    ap.add_argument("--agents", nargs="*", default=["ACTIVE", "LAZY"])
    ap.add_argument("--balance", type=float, default=100000.0)
    ap.add_argument("--override", nargs="*", default=[],
                    help="dotted config overrides, e.g. traders.ACTIVE.exit.fast_cut=false")
    ap.add_argument("--label", default="")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(message)s")

    settings = yaml.safe_load(open("config/settings.yaml", encoding="utf-8"))
    risk_cfg = yaml.safe_load(open("config/risk_limits.yaml", encoding="utf-8"))
    tr_cfg = yaml.safe_load(open("config/traders.yaml", encoding="utf-8"))
    for ov in args.override:
        path, val = ov.split("=", 1)
        node = tr_cfg
        keys = path.split(".")
        for k in keys[:-1]:
            node = node.setdefault(k, {})
        node[keys[-1]] = yaml.safe_load(val)
        print(f"override {path} = {node[keys[-1]]!r}")
    tcfg = {k: v for k, v in tr_cfg["traders"].items() if k in args.agents}
    symbols = args.symbols or settings["symbols"]

    print(f"Loading {args.days} days of history for {len(symbols)} symbols from MT5 (read-only)...")
    data, specs, infos, start_ts = load_history(symbols, args.days)
    symbols = list(data)

    clock = Clock()
    broker = ReplayBroker(specs, float(risk_cfg.get("commission_per_lot_rt", 32.2)), args.balance)
    client = ReplayClient(broker, infos)
    bus = EventBus()
    db_path = os.path.join("data", "replay", "replay_state.db")
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    if os.path.exists(db_path):
        os.remove(db_path)
    state = StateStore(db_path=db_path, max_daily_loss_pct=float(risk_cfg.get("max_daily_loss_pct", 3.0)))
    state.balance = state.equity = state.daily_start_balance = args.balance
    hours = MarketHours(tr_cfg.get("market_hours"), clock=clock)
    control = TradingControl(list(tcfg), path=None)
    magic_to_agent = {int(c["magic"]): n for n, c in tcfg.items()}

    h1_times = {s: [b["time"] for b in data[s]["h1"]] for s in symbols}

    def h1_provider(symbol):
        bars = data[symbol]["h1"]
        i = bisect.bisect_right(h1_times[symbol], clock() - H1)   # bars fully closed by now
        closed = bars[max(0, i - 299):i]
        if not closed:
            return None
        last = closed[-1]["close"]
        return closed + [{"time": closed[-1]["time"] + H1, "open": last, "high": last, "low": last, "close": last}]

    traders = []
    if "ACTIVE" in tcfg:
        traders.append(ActiveTrader(tcfg["ACTIVE"], state, mt5_client=client, event_bus=bus, risk_config=risk_cfg,
                                    settings=settings, clock=clock))
    if "LAZY" in tcfg:
        traders.append(LazyTrader(tcfg["LAZY"], state, mt5_client=client, h1_provider=h1_provider, clock=clock))

    FeatureAgent(bus).start()
    RegimeAgent(bus, state).start()
    StrategyAgent(bus, state, traders, control=control, market_hours=hours).start()
    risk = RiskAgent(bus, risk_cfg, state, mt5_client=client, control=control, market_hours=hours, db_path=db_path)
    risk.start()
    exe = ExecutionAgent(bus, client, state, magic_to_agent=magic_to_agent, clock=clock)
    exe.is_running = True
    exe.exit_manager = ExitManager(state, client, exe, tcfg, hours,
                                   commission_per_lot_rt=float(risk_cfg.get("commission_per_lot_rt", 32.2)), clock=clock,
                                   h1_trend=H1Trend(h1_provider))

    closed = []
    bus.subscribe(EventType.ORDER_STATUS, lambda e: closed.append({
        "agent": e.payload.get("agent"), "symbol": e.payload["symbol"], "pnl": e.payload["pnl"],
        "reason": e.payload.get("close_reason"), "time": clock()}) if e.payload.get("status") == "CLOSED" else None)
    rejects = defaultdict(int)
    bus.subscribe(EventType.ORDER_REJECTED, lambda e: rejects.__setitem__(e.payload["reason"][:45], rejects[e.payload["reason"][:45]] + 1))
    risk._signal_reject_cooldown = 0  # count every rejection in replay

    lazy = next((t for t in traders if t.name == "LAZY"), None)
    lazy_gates = defaultdict(int)
    lazy_best = []

    # Unified M5 timeline
    idx = {s: {b["time"]: i for i, b in enumerate(data[s]["m5"])} for s in symbols}
    timeline = sorted({b["time"] for s in symbols for b in data[s]["m5"] if b["time"] >= start_ts})
    print(f"Replaying {len(timeline)} M5 steps ({dt.datetime.fromtimestamp(timeline[0], UTC):%Y-%m-%d} -> "
          f"{dt.datetime.fromtimestamp(timeline[-1], UTC):%Y-%m-%d}) ...")
    t0 = time.time()
    point = {s: infos[s].point for s in symbols}
    for n, ts in enumerate(timeline):
        clock.t = float(ts)
        now_dt = dt.datetime.fromtimestamp(ts, UTC)
        state.rollover_if_new_day(now_dt)
        active = []
        for s in symbols:
            i = idx[s].get(ts)
            if i is None or i < 250:
                continue
            bars = data[s]["m5"]
            prev, cur = bars[i - 1], bars[i]
            spread_px = max(cur["spread"], 1) * point[s]
            broker.process_bar(s, prev, max(prev["spread"], 1) * point[s])
            broker.set_price(s, cur["open"], spread_px)
            active.append((s, i, spread_px))
        exe._sync_once()
        exe.exit_manager.manage()
        for s, i, spread_px in active:
            bars = data[s]["m5"]
            cur = bars[i]
            window = [{k: b[k] for k in ("time", "open", "high", "low", "close")} for b in bars[i - 250:i]]
            window.append({"time": cur["time"], "open": cur["open"], "high": cur["open"], "low": cur["open"], "close": cur["open"]})
            bid = cur["open"]
            bus.publish(Event(EventType.MARKET_DATA, {
                "symbol": s, "bid": bid, "ask": bid + spread_px, "spread": spread_px, "last_price": bid,
                "tick_time": float(ts), "ohlc": window, "session": _session(now_dt.hour)}, timestamp=float(ts)))
        if lazy is not None and lazy.last_scan.get("time") == clock.t:
            cands = lazy.last_scan.get("candidates", [])
            for c in cands:
                lazy_gates["OK score>=min" if c.get("ok") and c.get("score", 0) >= lazy.min_score else
                           (f"ok but score<{lazy.min_score:.0f}" if c.get("ok") else (c.get("notes") or ["?"])[0].split(" (")[0])] += 1
            oks = [c["score"] for c in cands if c.get("ok")]
            if oks:
                lazy_best.append(max(oks))
        if n and n % 2000 == 0:
            el = time.time() - t0
            print(f"  {n}/{len(timeline)} steps | {len(closed)} closed | balance ${broker.balance:,.2f} | "
                  f"{el:.0f}s elapsed, ~{el / n * (len(timeline) - n):.0f}s left")

    # close anything still open at the end at the last price
    for t in list(broker.positions):
        exe.close_position(t, "END_OF_REPLAY")

    summary = summarize(closed, args.balance, args.days)
    result = {"label": args.label, "overrides": args.override, "days": args.days, "symbols": symbols, "start_balance": args.balance,
              "end_balance": round(broker.balance, 2), "agents": summary,
              "top_rejections": dict(sorted(rejects.items(), key=lambda kv: -kv[1])[:12]),
              "lazy_gate_stats": dict(sorted(lazy_gates.items(), key=lambda kv: -kv[1])[:15]),
              "lazy_scores_seen": sorted(lazy_best)[-15:]}
    os.makedirs("data/replay", exist_ok=True)
    out = f"data/replay/replay_{dt.datetime.now():%Y%m%d_%H%M%S}{'_' + args.label if args.label else ''}.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    print(json.dumps(result, indent=2))
    print(f"\nSaved {out} ({time.time() - t0:.0f}s)")


def _session(hour):
    if 8 <= hour < 13:
        return "LONDON"
    if 13 <= hour < 17:
        return "LONDON_NY_OVERLAP"
    if 17 <= hour < 21:
        return "NEW_YORK"
    return "SYDNEY" if hour >= 21 else "TOKYO"


if __name__ == "__main__":
    main()
