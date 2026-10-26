import time
import logging
import os
import yaml
from core.event_bus import EventBus
from core.state import StateStore, MarketRegime
from core.supervisor import SupervisorAgent

from agents.data_agent import DataAgent
from agents.feature_agent import FeatureAgent
from agents.regime_agent import RegimeAgent
from agents.strategy_agent import StrategyAgent
from agents.risk_agent import RiskAgent
from agents.execution_agent import ExecutionAgent
from agents.audit_agent import AuditAgent
from agents.alert_agent import AlertAgent

from strategies.patterns.adaptive_controller import AdaptivePatternController

from utils.mt5_client import MT5Client
from utils.logger import setup_logging

def main():
    setup_logging()
    logger = logging.getLogger("mt5_agent_system.main")
    logger.info("Initializing MT5 Agent System...")

    # MT5 Client Setup
    mt5_client = MT5Client()
    mt5_client.initialize()

    # Initialize Core
    event_bus = EventBus()
    state_store = StateStore()
    state_store.recover_state(mt5_client=mt5_client)
    supervisor = SupervisorAgent(event_bus)

    # Load Settings
    settings = {}
    settings_path = "config/settings.yaml"
    if os.path.exists(settings_path):
        try:
            with open(settings_path, "r") as f:
                settings = yaml.safe_load(f) or {}
            logger.info(f"Loaded platform settings from {settings_path}")
        except Exception as e:
            logger.error(f"Failed to load settings: {e}")

    symbols = settings.get("symbols", ["EURUSD", "GBPUSD", "XAUUSD", "NAS100"])
    magic_number = settings.get("magic_number", 123456)
    deviation = settings.get("trade_deviation", 10)

    # Sync live demo account balance
    acc = mt5_client.get_account_info()
    if acc and 'balance' in acc:
        state_store.balance = float(acc['balance'])
        logger.info(f"Connected to MT5 Demo Account '{acc.get('name')}' (Login: {acc.get('login')}) on {acc.get('server')}. Balance: ${state_store.balance:,.2f} {acc.get('currency', 'USD')}")

    # Load Configs from YAML
    config_path = "config/risk_limits.yaml"
    if os.path.exists(config_path):
        try:
            with open(config_path, "r") as f:
                risk_config = yaml.safe_load(f) or {}
            logger.info(f"Loaded risk limits config from {config_path}")
        except Exception as e:
            logger.error(f"Failed to load yaml config: {e}. Using defaults.")
            risk_config = {"max_daily_loss_pct": 3.0, "max_spread_points": 20, "max_consecutive_losses": 3}
    else:
        risk_config = {"max_daily_loss_pct": 3.0, "max_spread_points": 20, "max_consecutive_losses": 3}

    # Load Alert Credentials
    credentials = {}
    creds_path = "config/credentials.yaml"
    if os.path.exists(creds_path):
        try:
            with open(creds_path, "r") as f:
                credentials = yaml.safe_load(f) or {}
            logger.info(f"Loaded credentials from {creds_path}")
        except Exception as e:
            logger.error(f"Failed to load credentials config: {e}")

    # Load DB Config
    db_config = {}
    db_config_path = "config/db_config.yaml"
    if os.path.exists(db_config_path):
        try:
            with open(db_config_path, "r") as f:
                db_config = yaml.safe_load(f) or {}
            logger.info(f"Loaded database config from {db_config_path}")
        except Exception as e:
            logger.error(f"Failed to load DB config: {e}")

    pg_config = None
    if db_config.get("database_type") == "postgres":
        pg_config = {
            "host": db_config.get("host", "localhost"),
            "port": int(db_config.get("port", 5432)),
            "database": db_config.get("database", "mt5_trading"),
            "user": db_config.get("user", "postgres"),
            "password": db_config.get("password", "")
        }

    # Initialize Adaptive Multi-Pattern Controller
    # Single controller routes to RANGE/TREND/VOLATILITY patterns based on regime
    adaptive_controller = AdaptivePatternController(
        mt5_client=mt5_client,
        event_bus=event_bus,
        magic_number=magic_number,
        risk_config=risk_config,
        settings=settings
    )
    strategies = {
        MarketRegime.UPTREND: adaptive_controller,
        MarketRegime.DOWNTREND: adaptive_controller,
        MarketRegime.SIDEWAYS: adaptive_controller,
        MarketRegime.VOLATILE: adaptive_controller,
        MarketRegime.NEWS: adaptive_controller,
    }

    # Initialize Agents
    exec_tf = settings.get("timeframes", {}).get("execution", "M5")
    data_agent = DataAgent(event_bus, mt5_client, symbols, timeframe_str=exec_tf)
    feature_agent = FeatureAgent(event_bus)
    regime_agent = RegimeAgent(event_bus, state_store)
    strategy_agent = StrategyAgent(event_bus, state_store, strategies)
    risk_agent = RiskAgent(event_bus, risk_config, state_store, mt5_client=mt5_client)
    execution_agent = ExecutionAgent(event_bus, mt5_client, state_store, magic_number=magic_number, deviation=deviation)
    audit_agent = AuditAgent(event_bus, pg_config=pg_config)
    alert_agent = AlertAgent(event_bus, credentials)

    # Register Agents with Supervisor
    supervisor.register_agent(data_agent)
    supervisor.register_agent(feature_agent)
    supervisor.register_agent(regime_agent)
    supervisor.register_agent(strategy_agent)
    supervisor.register_agent(risk_agent)
    supervisor.register_agent(execution_agent)
    supervisor.register_agent(audit_agent)
    supervisor.register_agent(alert_agent)


    # Start Dashboard
    try:
        from dashboard.app import start_dashboard
        start_dashboard(event_bus, state_store, "data/trading_system.db", port=5000, mt5_client=mt5_client)
        logger.info("Web Dashboard daemon started on port 5000")
    except Exception as e:
        logger.error(f"Failed to start web dashboard: {e}")

    try:
        # Start the system
        supervisor.start_all()
        
        # Keep main thread alive
        while supervisor.is_running:
            time.sleep(1)
            
    except KeyboardInterrupt:
        logger.info("Keyboard interrupt received. Shutting down...")
    finally:
        supervisor.stop_all()
        mt5_client.shutdown()

if __name__ == "__main__":
    main()
