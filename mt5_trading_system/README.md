# MetaTrader 5 Multi-Agent Algorithmic Trading Platform

A production-grade, event-driven, multi-agent automated trading platform written in Python, interfacing directly with the **MetaTrader 5 (MT5)** terminal. The platform uses a real-time market regime detection engine to dynamically switch strategies, manage portfolio-level exposure, and execute orders with strict risk guardrails.

---

## 🏗 Architecture Overview

The system utilizes a decoupled, asynchronous agent-based architecture coordinated by a central, in-memory **EventBus**:

```mermaid
graph TD
    DataAgent[DataAgent] -->|MARKET_DATA| EventBus(EventBus)
    FeatureAgent[FeatureAgent] -->|FEATURES| EventBus
    RegimeAgent[RegimeAgent] -->|REGIME_CHANGE| EventBus
    StrategyAgent[StrategyAgent] -->|TRADE_INTENT| EventBus
    RiskAgent[RiskAgent] -->|ORDER_APPROVED / REJECTED| EventBus
    ExecutionAgent[ExecutionAgent] -->|ORDER_STATUS| EventBus
    AuditAgent[AuditAgent] -->|Logs database| EventBus
    Supervisor[Supervisor Watchdog] -->|Monitors heartbeats| EventBus
```

### 🛰 Agent Responsibilities
1. **DataAgent (`agents/data_agent.py`):** Fetches live ticks, monitors bid/ask spreads, and streams real-time market candles into the EventBus.
2. **FeatureAgent (`agents/feature_agent.py`):** Computes rolling technical indicators (EMA, ATR, RSI, ADX, MACD, and Bollinger Bands) and consolidation squeeze triggers.
3. **RegimeAgent (`agents/regime_agent.py`):** Dynamically classifies the current market regime (`UPTREND`, `DOWNTREND`, `SIDEWAYS`, `VOLATILE`, or `NEWS`).
4. **StrategyAgent (`agents/strategy_agent.py`):** Maps the current regime to the active strategy (Uptrend/Downtrend trend-following, or Sideways mean-reversion).
5. **RiskAgent (`agents/risk_agent.py`):** Evaluates trade intents against strict portfolio risk caps (max 5.0%), USD correlation limits, consecutive loss thresholds, and daily drawdowns. Dynamically sizes lots based on SL distance.
6. **ExecutionAgent (`agents/execution_agent.py`):** Dispatches trades to the MT5 terminal and manages the Order State Machine (`PENDING`, `FILLED`, `PARTIAL`, `CLOSED`, `CANCELLED`).
7. **AuditAgent (`agents/audit_agent.py`):** Records all ticks, regimes, indicators, trade events, and execution logs to a persistent SQLite/PostgreSQL store.
8. **SupervisorAgent (`core/supervisor.py`):** A daemon thread checking agent heartbeats and system health metrics (CPU, RAM growth, DB size, and event latency lag).

---

## 📁 Repository Directory Structure

```text
mt5_trading_system/
├── agents/                 # Multi-agent implementations
│   ├── base_agent.py       # Base agent class with heartbeat telemetry
│   ├── data_agent.py       # Live tick and candle streamer
│   ├── feature_agent.py    # Math/indicator processing agent
│   ├── regime_agent.py     # Market state detector
│   ├── strategy_agent.py   # Strategy switching orchestrator
│   ├── risk_agent.py       # Sizing & global portfolio risk validator
│   ├── execution_agent.py  # MT5 order sender
│   └── audit_agent.py      # SQLite logger agent
├── config/                 # System configuration
│   └── risk_limits.yaml    # Cooldowns, risk metrics, and drawdown rules
├── core/                   # Core system engines
│   ├── event_bus.py        # Central event publisher/subscriber
│   ├── state.py            # Global memory state
│   └── supervisor.py       # Heartbeat supervisor & watchdog
├── dashboard/              # Monitoring UI
│   ├── app.py              # Flask server
│   └── static/             # Frontend app files
├── scripts/                # Utility & startup scripts
├── strategies/             # Regime strategies
│   ├── base_strategy.py    # Common strategy base class
│   ├── uptrend.py          # Trend-following buy breakout
│   ├── downtrend.py        # Trend-following sell breakout
│   └── sideways.py         # Volatility squeeze mean-reversion
├── tests/                  # Replay backtester & unit tests
│   └── replay/
│       └── backtester.py   # Historic candle stream replay simulator
└── utils/                  # Utility classes
    ├── analytics.py        # Transition matrix and metrics engine
    ├── db_logger.py        # SQLite/PostgreSQL interface
    └── mt5_client.py       # Dynamic MT5 connector with auto-recovery
```

---

## ⚙️ Configuration

System parameters and risk limits are configured in `config/risk_limits.yaml`:
```yaml
risk_per_trade_pct: 1.0        # Risk 1.0% of balance per trade
max_portfolio_risk_pct: 5.0    # Cap aggregate open SL risk at 5.0%
max_daily_loss_pct: 3.0        # Max daily loss drawdown cap
max_consecutive_losses: 3      # Consecutive loss shutdown trigger
max_spread_points: 20          # Filter wide spreads
atr_threshold: 0.0012          # Volatility positioning filter
```

---

## 🔬 Testing & Validation

To validate the multi-agent execution pipeline without live connection dependencies, run the historical replay harness:

```bash
python tests/replay/backtester.py
```

To view advanced performance metrics, regime win rates, and matrix transitions:

```bash
python -c "from utils.analytics import PerformanceAnalytics; print(PerformanceAnalytics('data/backtest_system.db').generate_report())"
```
