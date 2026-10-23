import logging
import math
import sqlite3
import os
import datetime

logger = logging.getLogger("mt5_agent_system.recovery_manager")


class RecoveryManager:
    """
    Tracks the persistent initial-balance baseline and provides cost-aware
    trade approval logic for the RiskAgent.

    FBL Global commission observed from MT5 history:
      0.16 lots -> approx $5.16  => approx $32.25 per lot round-trip
      0.33 lots -> approx $10.62 => approx $32.18 per lot round-trip

    Design rules
    ------------
    * Baseline is persisted in SQLite so restarts do not reset it.
    * Lot sizes are NEVER increased to chase a recovery target.
    * Approval requires positive expected net profit AND all RiskAgent checks.
    """

    DEFAULT_COMMISSION_PER_LOT = 32.0  # USD, round-trip both legs

    def __init__(
        self,
        initial_balance=100_000.0,
        db_path="data/trading_system.db",
        commission_per_lot=None,
        slippage_pct_of_sl=0.05,
        min_rr_after_cost=1.0,
    ):
        if commission_per_lot is None:
            commission_per_lot = self.DEFAULT_COMMISSION_PER_LOT
        self.db_path = db_path
        self.commission_per_lot = float(commission_per_lot)
        self.slippage_pct_of_sl = float(slippage_pct_of_sl)
        self.min_rr_after_cost = float(min_rr_after_cost)
        self._baseline = self._load_or_set_baseline(float(initial_balance))
        logger.info(
            "[RecoveryManager] Baseline: $%.2f | Commission: $%.2f/lot RT | Min net RR: %.2f",
            self._baseline, self.commission_per_lot, self.min_rr_after_cost,
        )

    # ---------- Baseline persistence ----------

    def _load_or_set_baseline(self, fallback):
        if not os.path.exists(self.db_path):
            return fallback
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            cursor.execute(
                "CREATE TABLE IF NOT EXISTS recovery_baseline "
                "(id INTEGER PRIMARY KEY CHECK (id = 1), "
                " baseline REAL NOT NULL, set_at TEXT NOT NULL)"
            )
            cursor.execute("SELECT baseline FROM recovery_baseline WHERE id = 1")
            row = cursor.fetchone()
            if row:
                baseline = float(row[0])
                conn.close()
                logger.info("[RecoveryManager] Restored persisted baseline: $%.2f", baseline)
                return baseline
            cursor.execute(
                "INSERT OR REPLACE INTO recovery_baseline VALUES (1, ?, ?)",
                (fallback, datetime.datetime.now(datetime.timezone.utc).isoformat()),
            )
            conn.commit()
            conn.close()
            logger.info("[RecoveryManager] Persisted new baseline: $%.2f", fallback)
            return fallback
        except Exception as exc:
            logger.warning("[RecoveryManager] DB access error: %s", exc)
            return fallback

    @property
    def baseline(self):
        return self._baseline

    # ---------- Recovery accounting ----------

    def recovery_target(self, current_balance):
        """Returns net profit needed to restore account to baseline (0 if already above)."""
        return max(0.0, self._baseline - current_balance)

    def recovery_progress_pct(self, current_balance):
        """Returns how far along recovery is (0 to 100 percent)."""
        if self._baseline <= 0:
            return 100.0
        return min(100.0, (current_balance / self._baseline) * 100.0)

    # ---------- Cost estimation ----------

    def estimate_round_trip_cost(
        self,
        volume_lots,
        spread_price,
        sl_distance_price,
        tick_value_per_lot=1.0,
        tick_size=0.00001,
    ):
        """
        Estimates total monetary round-trip cost in account currency.
        Components: commission (both legs) + spread entry cost + slippage allowance.
        """
        if volume_lots <= 0:
            return 0.0

        commission_cost = self.commission_per_lot * volume_lots

        spread_ticks = spread_price / tick_size if tick_size > 0 else 0.0
        spread_cost = spread_ticks * tick_value_per_lot * volume_lots

        sl_ticks = sl_distance_price / tick_size if tick_size > 0 else 0.0
        slippage_cost = sl_ticks * tick_value_per_lot * volume_lots * self.slippage_pct_of_sl

        return commission_cost + spread_cost + slippage_cost

    def expected_net_profit(
        self,
        gross_profit_at_tp,
        gross_loss_at_sl,
        total_cost,
        win_probability=0.50,
    ):
        """
        E[net] = P(win) * (TP_gross - cost) - P(loss) * (SL_gross + cost)

        Positive value => trade has edge after costs.
        Negative or zero => costs erode edge; block the trade.
        """
        if not (0.0 <= win_probability <= 1.0):
            return -math.inf
        loss_prob = 1.0 - win_probability
        net_win = gross_profit_at_tp - total_cost
        net_loss = gross_loss_at_sl + total_cost
        return win_probability * net_win - loss_prob * net_loss

    def cost_adjusted_rr(self, gross_profit_at_tp, gross_loss_at_sl, total_cost):
        """Net RR after costs: (TP_gross - cost) / (SL_gross + cost)."""
        net_win = gross_profit_at_tp - total_cost
        net_loss = gross_loss_at_sl + total_cost
        if net_loss <= 0:
            return 0.0
        return max(0.0, net_win / net_loss)

    # ---------- Public approval gate (called from RiskAgent) ----------

    def approve_trade_cost(
        self,
        symbol,
        volume_lots,
        gross_profit_at_tp,
        gross_loss_at_sl,
        spread_price,
        sl_distance_price,
        tick_value_per_lot,
        tick_size,
        win_probability=0.50,
    ):
        """
        Returns (approved: bool, reason: str, metrics: dict).

        Approves only when ALL three conditions are met:
          1. Estimated round-trip cost < gross TP profit
          2. Net reward-to-risk ratio after costs >= self.min_rr_after_cost
          3. Expected net profit E[net] > 0
        """
        metrics = {}

        total_cost = self.estimate_round_trip_cost(
            volume_lots=volume_lots,
            spread_price=spread_price,
            sl_distance_price=sl_distance_price,
            tick_value_per_lot=tick_value_per_lot,
            tick_size=tick_size,
        )
        metrics["estimated_cost"] = round(total_cost, 4)
        metrics["gross_tp_profit"] = round(gross_profit_at_tp, 4)
        metrics["gross_sl_loss"] = round(gross_loss_at_sl, 4)

        # Rule 1: cost must not consume all gross TP profit
        if total_cost >= gross_profit_at_tp:
            reason = (
                "[%s] CostFilter REJECT: round-trip cost $%.2f >= gross TP $%.2f. "
                "Trade not worthwhile." % (symbol, total_cost, gross_profit_at_tp)
            )
            return False, reason, metrics

        # Rule 2: net reward-to-risk must clear minimum
        net_rr = self.cost_adjusted_rr(gross_profit_at_tp, gross_loss_at_sl, total_cost)
        metrics["net_rr"] = round(net_rr, 3)
        if net_rr < self.min_rr_after_cost:
            reason = (
                "[%s] CostFilter REJECT: net RR after costs %.2f < minimum %.2f"
                % (symbol, net_rr, self.min_rr_after_cost)
            )
            return False, reason, metrics

        # Rule 3: positive expectancy
        e_net = self.expected_net_profit(
            gross_profit_at_tp=gross_profit_at_tp,
            gross_loss_at_sl=gross_loss_at_sl,
            total_cost=total_cost,
            win_probability=win_probability,
        )
        metrics["expected_net"] = round(e_net, 4)
        if e_net <= 0.0:
            reason = (
                "[%s] CostFilter REJECT: E[net] $%.2f <= 0 "
                "(P_win=%.0f%%, cost=$%.2f)"
                % (symbol, e_net, win_probability * 100, total_cost)
            )
            return False, reason, metrics

        reason = (
            "[%s] CostFilter OK: net_RR=%.2f, E[net]=$%.2f, cost=$%.2f"
            % (symbol, net_rr, e_net, total_cost)
        )
        return True, reason, metrics
