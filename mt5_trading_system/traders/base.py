from core.state import MarketRegime


class Trader:
    """
    A trading agent: turns MarketState updates into trade intents.
    Identity, risk and limits come from config/traders.yaml -> traders.<NAME>.
    """
    name = "BASE"

    def __init__(self, cfg: dict, state_store):
        self.cfg = cfg or {}
        self.state = state_store
        self.magic = int(self.cfg["magic"])
        self.risk_pct = float(self.cfg.get("risk_per_trade_pct", 0.25))
        self.min_rr = float(self.cfg.get("min_reward_to_risk", 1.5))
        self.no_trade_regimes = {MarketRegime[r] for r in self.cfg.get("no_trade_regimes", [])}

    def open_positions(self, symbol: str | None = None) -> list[dict]:
        return [p for p in self.state.positions_snapshot()
                if p.get("agent") == self.name and (symbol is None or p.get("symbol") == symbol)]

    def can_trade(self, market_state) -> str | None:
        """Common gates. Returns a reason string when the trader must stay out, else None."""
        if market_state.regime in self.no_trade_regimes:
            return f"{market_state.regime.name} regime frozen"
        return None

    def analyze(self, market_state):  # pragma: no cover - interface
        raise NotImplementedError

    def tag(self, intent: dict) -> dict:
        intent.update({"agent": self.name, "magic": self.magic, "risk_pct": self.risk_pct,
                       "min_rr": self.min_rr})
        return intent
