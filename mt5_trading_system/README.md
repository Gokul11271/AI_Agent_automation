# MT5 Dual-Agent Trading Platform

An event-driven trading bot for the **MetaTrader 5** terminal, written in Python. It has two
independent trading agents and a private web panel for monitoring and control. It is designed
to run 24/5 on a Windows PC.

| Agent | What it does | Magic | Risk / trade | Reward:risk |
|---|---|---|---|---|
| **ACTIVE** | Follows the market. Picks a RANGE, TREND or VOLATILITY pattern from the current regime (sideways / up / down / volatile) and trades M5 entries. | 223001 | 0.25 % | ≥ 1.5 |
| **LAZY** | Takes at most **one** trade a day: the best-scoring H1 trend-pullback setup with an M5 confirmation. Then it sleeps. | 223002 | 0.50 % | 2.0 |

Both agents share one exit policy, the **profit lock**:
- Reaching take-profit is the full win (100 %).
- Once a trade has been 50 % of the way to its target, it may not give back below 30 % of
  the target, and the lock trails 40 % behind the best level reached. The broker SL is moved
  to the lock level, so it is enforced even if the bot is offline.
- The ACTIVE agent also cuts losers early when the regime flips against them or momentum
  stays adverse.

> No strategy wins every trade. The edge here comes from selectivity and from winners being
> larger than losers. Check `tests/replay/replay_traders.py` results and the demo track record
> before risking real money.

## Quick start

```powershell
pip install -r requirements.txt
copy config\panel.env.example config\panel.env    # set PANEL_PASSWORD / PANEL_SECRET
python main.py                  # live: uses whatever account the MT5 terminal is logged into
python main.py --mode mock      # simulated broker, no real orders, separate DB (data/mock/)
```
Open <http://127.0.0.1:5000> and sign in. To run it 24/5 and reach the panel from your phone,
see **[deploy/tunnel.md](deploy/tunnel.md)**.

Safety rails:
- The bot refuses to trade on a **real** account unless `ALLOW_REAL_ACCOUNT=1` is set.
- If the MT5 terminal disconnects, the bot stops placing orders and keeps tracking positions
  until it reconnects. It never falls back to simulated prices in live mode.

## Architecture

```
DataAgent ─MARKET_DATA─► FeatureAgent ─FEATURES─► RegimeAgent (StateStore, REGIME_CHANGE)
    │
    └─MARKET_DATA─► StrategyAgent ─► ActiveTrader / LazyTrader ─TRADE_INTENT─► RiskAgent
                                                                    │ ORDER_APPROVED
                                                                    ▼
                         ExitManager ◄── ExecutionAgent (broker sync 1 s) ─ORDER_STATUS─► AuditAgent (SQLite)
                                                                                     └─► AlertAgent (Telegram/Discord)
Supervisor watchdog · MT5 reconnect monitor · Web panel (FastAPI, 127.0.0.1:5000)
```

- The event bus is synchronous. One DataAgent pass runs every symbol through features,
  regime, traders, risk and execution, in that order.
- **RiskAgent** checks, in order:
  1. agent run-state and market hours;
  2. price sanity and reward:risk;
  3. cooldowns;
  4. daily loss limit (realized + floating, resets 00:00 UTC);
  5. loss streaks;
  6. spread limit per asset class;
  7. position size from the agent's risk %;
  8. exposure, portfolio risk and USD-direction correlation;
  9. commission-aware expectancy.
- **ExecutionAgent**:
  - gives every order exactly one final status (FILLED or REJECTED);
  - records every close with net P&L from broker deal history and a `close_reason`
    (`TAKE_PROFIT`, `STOP_LOSS`, `PROFIT_LOCK…`, `FAST_CUT…`, `REGIME_FLIP…`,
    `WEEKEND_FLATTEN`, `PANEL_STOP`, …).
- **Market hours (UTC):**
  - new entries Mon 00:05 → Fri 20:00;
  - ACTIVE positions are flattened Fri 20:45;
  - polling slows at weekends.

## Folder layout

```text
mt5_trading_system/
├── main.py                 entry point (--mode live|mock, --no-panel, --port)
├── agents/                 data, feature, regime, strategy (router), risk, execution, audit, alert
├── traders/                active_trader, lazy_trader, exit_manager (profit lock / fast cut)
├── strategies/patterns/    range_grid, trend_grid, volatility_defensive, adaptive_controller, gaps
├── strategies/legacy/      original single-regime strategies (old backtester only)
├── core/                   event_bus, state, control (agent run-state), market_hours, supervisor, recovery_manager
├── utils/                  mt5_client (live + mock broker), symbols (asset classes), indicators, db_logger, analytics
├── dashboard/              FastAPI panel + login (auth.py), static/ (index, login, panel.js/css)
├── config/                 settings.yaml, risk_limits.yaml, traders.yaml, *.example templates
├── deploy/                 run_bot.ps1 (auto-restart), register_task.ps1, tunnel.md
├── scripts/diagnostics/    check_pnl, why_losing, inspect_*, check_mt5_history
├── scripts/maintenance/    clean_trades_db (one-off audit cleanup), cleanup_db
├── scripts/manual/         demo_smoke (1 demo order end-to-end), alerts_smoke
├── tests/unit/             pytest suite
└── tests/replay/           replay_traders.py (both agents on MT5 history), backtester.py (legacy)
```

## Configuration

| File | Contents |
|---|---|
| `config/traders.yaml` | Per-agent magic, risk %, reward:risk, limits, Lazy setup thresholds, exit (profit-lock) thresholds, market hours |
| `config/risk_limits.yaml` | Portfolio limits: daily loss %, portfolio risk %, max lots, spread limits per asset class, cooldowns, commission |
| `config/settings.yaml` | Symbols and timeframes |
| `config/panel.env` | Panel password and session secret (gitignored) |
| `config/credentials.yaml` | Telegram/Discord alert tokens (gitignored) |

## Testing

```powershell
python -m pytest                                         # unit tests (no terminal needed)
python tests/replay/replay_traders.py --days 60          # both agents on 60 days of MT5 history
python scripts/manual/demo_smoke.py EURUSD_              # one 0.01-lot order on the DEMO account
python scripts/diagnostics/check_pnl.py                  # today's realized P&L by symbol
```

Trade rows in `data/trading_system.db` have these statuses:

| Status | Meaning |
|---|---|
| `PENDING` | Sent, awaiting a final status |
| `OPEN` | Filled |
| `CLOSED` | Closed |
| `REJECTED` | Refused by the broker or pre-flight checks |
| `STALE` | Never received a final status |
| `VOID` | Not a real trade (for example, legacy mock artefacts) |

Analytics and the panel count only `CLOSED` rows.
