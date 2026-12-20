"""
MT5 dual-agent trading platform.

    python main.py                 # live: real MT5 terminal (demo or real account it is logged into)
    python main.py --mode mock     # offline simulated broker, no real orders
    python main.py --no-panel      # without the web control panel

Pipeline per tick (synchronous, on the DataAgent thread):
    DataAgent -> FeatureAgent -> RegimeAgent -> StrategyAgent(ACTIVE, LAZY) -> RiskAgent -> ExecutionAgent
Background: ExecutionAgent broker sync + ExitManager (1s), Supervisor watchdog (5s),
MT5 reconnect monitor (10s), AlertAgent sender, web panel.
"""
import argparse
import logging
import os
import time

import yaml

from agents.alert_agent import AlertAgent
from agents.audit_agent import AuditAgent
from agents.data_agent import DataAgent
from agents.execution_agent import ExecutionAgent
from agents.feature_agent import FeatureAgent
from agents.regime_agent import RegimeAgent
from agents.risk_agent import RiskAgent
from agents.strategy_agent import StrategyAgent
from core.control import TradingControl
from core.event_bus import EventBus
from core.market_hours import MarketHours
from core.state import StateStore
from core.supervisor import SupervisorAgent
from traders.active_trader import ActiveTrader
from traders.exit_manager import ExitManager
from traders.h1_trend import H1Trend
from traders.lazy_trader import LazyTrader
from utils.db_logger import DBLogger
from utils.logger import setup_logging
from utils.mt5_client import MT5Client

LIVE_DB_PATH = "data/trading_system.db"
MOCK_DB_PATH = "data/mock/trading_system.db"   # simulated trades never mix with real records


def load_yaml(path, default=None):
    if not os.path.exists(path):
        return default if default is not None else {}
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or (default if default is not None else {})


def parse_args():
    ap = argparse.ArgumentParser(description="MT5 dual-agent trading platform")
    ap.add_argument("--mode", choices=["live", "mock"], default="live")
    ap.add_argument("--no-panel", action="store_true")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PANEL_PORT", 5000)))
    return ap.parse_args()


def main():
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    os.makedirs("data/logs", exist_ok=True)
    setup_logging()
    log = logging.getLogger("mt5_agent_system.main")
    args = parse_args()

    settings = load_yaml("config/settings.yaml")
    risk_cfg = load_yaml("config/risk_limits.yaml")
    traders_cfg = load_yaml("config/traders.yaml")
    credentials = load_yaml("config/credentials.yaml")
    db_cfg = load_yaml("config/db_config.yaml")
    pg_config = None
    if db_cfg.get("database_type") == "postgres":
        pg_config = {k: db_cfg.get(k) for k in ("host", "port", "database", "user", "password")}

    symbols = settings.get("symbols", [])
    tcfg = {name: c for name, c in (traders_cfg.get("traders") or {}).items() if c.get("enabled", True)}
    magic_to_agent = {int(c["magic"]): name for name, c in tcfg.items()}
    market_hours = MarketHours(traders_cfg.get("market_hours"))
    DB_PATH = LIVE_DB_PATH if args.mode == "live" else MOCK_DB_PATH
    runtime_dir = "data/runtime" if args.mode == "live" else "data/mock"
    log.info(f"Starting in {args.mode.upper()} mode | {len(symbols)} symbols | agents {list(tcfg)} | DB {DB_PATH}")

    # --- broker
    mt5_client = MT5Client()
    mt5_client.initialize(mode=args.mode, commission_per_lot_rt=float(risk_cfg.get("commission_per_lot_rt", 32.2)))
    if args.mode == "live":
        for _ in range(30):
            if mt5_client.is_ready():
                break
            log.warning("Waiting for MT5 terminal connection...")
            time.sleep(2)
        acc = mt5_client.get_account_info()
        if acc:
            kind = {0: "DEMO", 1: "CONTEST", 2: "REAL"}.get(acc.get("trade_mode"), "?")
            log.info(f"MT5 account {acc.get('login')} on {acc.get('server')} [{kind}] "
                     f"balance {acc.get('balance'):,.2f} {acc.get('currency')}")
            if kind == "REAL" and os.environ.get("ALLOW_REAL_ACCOUNT") != "1":
                log.critical("Terminal is logged into a REAL account. Refusing to trade. "
                             "Set ALLOW_REAL_ACCOUNT=1 only when you deliberately go live.")
                mt5_client.shutdown()
                return 2

    # --- core
    bus = EventBus()
    state = StateStore(db_path=DB_PATH, max_daily_loss_pct=float(risk_cfg.get("max_daily_loss_pct", 3.0)))
    db = DBLogger(DB_PATH, pg_config=pg_config)
    state.recover_state(mt5_client=mt5_client, magic_to_agent=magic_to_agent)
    if mt5_client.is_ready():
        live = {p["ticket"] for p in (mt5_client.get_positions() or [])}

        def deals_lookup(ticket):
            deals = mt5_client.get_position_deals(ticket) or []
            if not deals:
                return None, None
            return round(sum(d.profit + d.swap + d.commission for d in deals), 2), float(deals[-1].price)
        db.reconcile(live, deals_lookup=deals_lookup)

    control = TradingControl(list(tcfg), path=f"{runtime_dir}/control.json")
    supervisor = SupervisorAgent(bus, db_path=DB_PATH)

    # --- traders
    traders = []
    if "ACTIVE" in tcfg:
        traders.append(ActiveTrader(tcfg["ACTIVE"], state, mt5_client=mt5_client, event_bus=bus,
                                    risk_config=risk_cfg, settings=settings))
    if "LAZY" in tcfg:
        traders.append(LazyTrader(tcfg["LAZY"], state, mt5_client=mt5_client))

    # --- agents (FeatureAgent/RegimeAgent must subscribe before StrategyAgent)
    data_agent = DataAgent(bus, mt5_client, symbols, timeframe_str=settings.get("timeframes", {}).get("execution", "M5"),
                           market_hours=market_hours)
    feature_agent = FeatureAgent(bus)
    regime_agent = RegimeAgent(bus, state)
    strategy_agent = StrategyAgent(bus, state, traders, control=control, market_hours=market_hours)
    risk_agent = RiskAgent(bus, risk_cfg, state, mt5_client=mt5_client, control=control, market_hours=market_hours)
    execution_agent = ExecutionAgent(bus, mt5_client, state, magic_to_agent=magic_to_agent,
                                     deviation=int(settings.get("trade_deviation", 10)))
    lazy = next((t for t in traders if t.name == "LAZY"), None)
    h1_source = lazy.h1_provider if lazy else LazyTrader({"magic": 0}, state, mt5_client=mt5_client).h1_provider
    execution_agent.exit_manager = ExitManager(state, mt5_client, execution_agent, tcfg, market_hours,
                                               commission_per_lot_rt=float(risk_cfg.get("commission_per_lot_rt", 32.2)),
                                               h1_trend=H1Trend(h1_source))
    audit_agent = AuditAgent(bus, db_logger=db)
    alert_agent = AlertAgent(bus, credentials)
    mt5_client.on_connection_change(alert_agent.on_connection_change)
    control.on_change(alert_agent.on_control_change)

    for agent in (data_agent, feature_agent, regime_agent, strategy_agent, risk_agent, execution_agent,
                  audit_agent, alert_agent):
        supervisor.register_agent(agent)

    # --- panel
    if not args.no_panel:
        try:
            from dashboard.app import PanelContext, start_dashboard
            from dashboard.auth import PanelAuth, load_env_file
            load_env_file("config/panel.env")
            ctx = PanelContext(state_store=state, control=control, executor=execution_agent, mt5_client=mt5_client,
                               market_hours=market_hours, db_path=DB_PATH, traders={t.name: t for t in traders},
                               risk_agent=risk_agent)
            start_dashboard(ctx, PanelAuth(), port=args.port)
        except Exception as e:
            log.error(f"Control panel failed to start: {e}", exc_info=True)

    try:
        supervisor.start_all()
        while supervisor.is_running:
            time.sleep(1)
    except KeyboardInterrupt:
        log.info("Ctrl+C received. Shutting down (open positions keep their broker SL/TP)...")
    finally:
        supervisor.stop_all()
        mt5_client.shutdown()
    if supervisor.killed:
        log.critical("Exited after an emergency stop; deploy/run_bot.ps1 will restart the bot.")
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
