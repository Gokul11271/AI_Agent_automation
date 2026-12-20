import os
import sqlite3
import numpy as np
import pandas as pd

class PerformanceAnalytics:
    def __init__(self, db_path="data/trading_system.db"):
        self.db_path = db_path

    def get_connection(self):
        return sqlite3.connect(self.db_path)

    def fetch_trades(self):
        query = """
        SELECT id, symbol, action, volume, price, sl, tp, pnl, status, timestamp, mode,
               (SELECT regime FROM regimes r 
                WHERE r.timestamp <= t.timestamp AND r.symbol = t.symbol 
                ORDER BY r.timestamp DESC LIMIT 1) as regime
        FROM trades t
        WHERE t.status = 'CLOSED'   -- VOID/STALE/REJECTED rows are not real trades
        """
        if not os.path.exists(self.db_path):
            return pd.DataFrame()
            
        try:
            with self.get_connection() as conn:
                df = pd.read_sql_query(query, conn)
                return df
        except Exception:
            return pd.DataFrame()

    def calculate_metrics_by_mode(self):
        """
        Calculates separate statistics for NORMAL vs LAZY execution modes.
        Computes expectancy, drawdown, win rate, profit factor, Sharpe, and return/drawdown ratio.
        """
        df = self.fetch_trades()
        if df.empty or 'mode' not in df.columns:
            return {}

        results = {}
        for mode_name in ['NORMAL', 'LAZY']:
            sub = df[df['mode'] == mode_name]
            closed = sub[sub['status'] == 'CLOSED']

            if closed.empty or len(closed) == 0:
                results[mode_name] = {
                    "total_trades": len(sub),
                    "closed_trades": 0,
                    "win_rate": 0.0,
                    "profit_factor": 0.0,
                    "expectancy": 0.0,
                    "max_drawdown": 0.0,
                    "sharpe_ratio": 0.0,
                    "total_pnl": 0.0,
                    "calmar_ratio": 0.0
                }
                continue

            total_closed = len(closed)
            wins = closed[closed['pnl'] > 0]
            losses = closed[closed['pnl'] < 0]

            win_rate = len(wins) / total_closed if total_closed > 0 else 0.0
            gross_profit = wins['pnl'].sum() if len(wins) > 0 else 0.0
            gross_loss = abs(losses['pnl'].sum()) if len(losses) > 0 else 0.0
            profit_factor = gross_profit / gross_loss if gross_loss > 0 else (gross_profit if gross_profit > 0 else 1.0)

            avg_win = wins['pnl'].mean() if len(wins) > 0 else 0.0
            avg_loss = losses['pnl'].mean() if len(losses) > 0 else 0.0
            expectancy = (win_rate * avg_win) + ((1 - win_rate) * avg_loss)

            balance = 10000.0
            b_hist = [balance]
            for pnl in closed['pnl']:
                balance += pnl
                b_hist.append(balance)
            peak = b_hist[0]
            max_dd = 0.0
            for b in b_hist:
                if b > peak: peak = b
                dd = (peak - b) / peak if peak > 0 else 0.0
                if dd > max_dd: max_dd = dd

            returns = closed['pnl']
            sharpe = (returns.mean() / returns.std() * np.sqrt(252)) if len(returns) > 1 and returns.std() > 0 else 0.0
            tot_pnl = closed['pnl'].sum()
            calmar = (tot_pnl / (max_dd * 10000.0)) if max_dd > 0 else (tot_pnl if tot_pnl > 0 else 0.0)

            results[mode_name] = {
                "total_trades": len(sub),
                "closed_trades": total_closed,
                "win_rate": win_rate,
                "profit_factor": profit_factor,
                "expectancy": expectancy,
                "max_drawdown": max_dd,
                "sharpe_ratio": sharpe,
                "total_pnl": tot_pnl,
                "calmar_ratio": calmar
            }

        return results

    def compare_modes(self):
        """
        Statistically compares NORMAL vs LAZY mode across expectancy, drawdown,
        and risk-adjusted return, selecting the superior execution style.
        """
        metrics = self.calculate_metrics_by_mode()
        n = metrics.get('NORMAL', {})
        l = metrics.get('LAZY', {})

        recommendation = "INSUFFICIENT_DATA"
        score_normal = 0
        score_lazy = 0

        if n.get('closed_trades', 0) >= 3 and l.get('closed_trades', 0) >= 3:
            # 1. Expectancy
            if n.get('expectancy', 0) > l.get('expectancy', 0): score_normal += 1
            else: score_lazy += 1

            # 2. Drawdown (lower is better)
            if n.get('max_drawdown', 1.0) < l.get('max_drawdown', 1.0): score_normal += 1
            else: score_lazy += 1

            # 3. Risk-Adjusted Return (Sharpe / Calmar)
            if n.get('sharpe_ratio', 0) > l.get('sharpe_ratio', 0): score_normal += 1
            else: score_lazy += 1

            if score_normal > score_lazy:
                recommendation = "NORMAL (Superior Expectancy & Sharpe)"
            elif score_lazy > score_normal:
                recommendation = "LAZY (Superior Drawdown Control & Expectancy)"
            else:
                recommendation = "TIE (Comparable Risk-Adjusted Metrics)"

        return {
            "metrics": metrics,
            "scores": {"NORMAL": score_normal, "LAZY": score_lazy},
            "selected_mode": recommendation
        }

    def calculate_metrics(self):
        df = self.fetch_trades()
        if df.empty or len(df) == 0:
            return {
                "total_trades": 0,
                "win_rate": 0.0,
                "profit_factor": 0.0,
                "expectancy": 0.0,
                "max_drawdown": 0.0,
                "sharpe_ratio": 0.0,
                "total_pnl": 0.0
            }

        # Filter only completed (CLOSED) trades for metrics calculation
        df_closed = df[df['status'] == 'CLOSED']
        if df_closed.empty or len(df_closed) == 0:
            return {
                "total_trades": len(df),
                "win_rate": 0.0,
                "profit_factor": 0.0,
                "expectancy": 0.0,
                "max_drawdown": 0.0,
                "sharpe_ratio": 0.0,
                "total_pnl": 0.0
            }

        total_trades = len(df_closed)
        wins = df_closed[df_closed['pnl'] > 0]
        losses = df_closed[df_closed['pnl'] < 0]
        
        win_rate = len(wins) / total_trades if total_trades > 0 else 0.0
        
        gross_profit = wins['pnl'].sum()
        gross_loss = abs(losses['pnl'].sum())
        
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else (gross_profit if gross_profit > 0 else 1.0)
        
        avg_win = wins['pnl'].mean() if len(wins) > 0 else 0.0
        avg_loss = losses['pnl'].mean() if len(losses) > 0 else 0.0
        expectancy = (win_rate * avg_win) + ((1 - win_rate) * avg_loss)
        
        # Max Drawdown
        balance = 10000.0
        balance_history = [balance]
        for pnl in df_closed['pnl']:
            balance += pnl
            balance_history.append(balance)
            
        peak = balance_history[0]
        max_dd = 0.0
        for bal in balance_history:
            if bal > peak:
                peak = bal
            dd = (peak - bal) / peak if peak > 0 else 0.0
            if dd > max_dd:
                max_dd = dd
                
        # Sharpe Ratio (using trade returns standard deviation)
        returns = df_closed['pnl']
        if len(returns) > 1 and returns.std() > 0:
            sharpe_ratio = returns.mean() / returns.std() * np.sqrt(252) # Annualized approximation
        else:
            sharpe_ratio = 0.0

        return {
            "total_trades": len(df),
            "win_rate": win_rate,
            "profit_factor": profit_factor,
            "expectancy": expectancy,
            "max_drawdown": max_dd,
            "sharpe_ratio": sharpe_ratio,
            "total_pnl": df_closed['pnl'].sum()
        }

    def get_regime_profitability(self):
        df = self.fetch_trades()
        if df.empty or 'regime' not in df.columns:
            return {}
            
        # Fill missing regimes with SIDEWAYS default
        df['regime'] = df['regime'].fillna('SIDEWAYS')
        df_closed = df[df['status'] == 'CLOSED']
        if df_closed.empty:
            return {}
        
        regime_stats = df_closed.groupby('regime').agg(
            total_trades=('pnl', 'count'),
            total_pnl=('pnl', 'sum'),
            win_rate=('pnl', lambda x: (x > 0).sum() / len(x) if len(x) > 0 else 0.0)
        ).to_dict(orient='index')
        
        return regime_stats

    def get_regime_transitions(self):
        if not os.path.exists(self.db_path):
            return {}
        try:
            with self.get_connection() as conn:
                df = pd.read_sql_query("SELECT symbol, regime, timestamp FROM regimes ORDER BY symbol, timestamp", conn)
                if df.empty or len(df) < 2:
                    return {}
                
                transitions = {}
                for symbol, group in df.groupby('symbol'):
                    group = group.sort_values('timestamp')
                    regimes = group['regime'].tolist()
                    for i in range(len(regimes) - 1):
                        from_r = regimes[i]
                        to_r = regimes[i+1]
                        if from_r != to_r:
                            key = (from_r, to_r)
                            transitions[key] = transitions.get(key, 0) + 1
                return transitions
        except Exception:
            return {}

    def get_cooldown_analytics(self):
        if not os.path.exists(self.db_path):
            return {"cooldown_rejections": 0, "consecutive_loss_rejections": 0}
        try:
            with self.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT message FROM errors WHERE component = 'RiskAgent'")
                rows = cursor.fetchall()
                cooldowns = 0
                losses = 0
                for (msg,) in rows:
                    if "cooldown" in msg.lower():
                        cooldowns += 1
                    if "consecutive losses" in msg.lower():
                        losses += 1
                return {
                    "cooldown_rejections": cooldowns,
                    "consecutive_loss_rejections": losses
                }
        except Exception:
            return {"cooldown_rejections": 0, "consecutive_loss_rejections": 0}

    def generate_report(self):
        metrics = self.calculate_metrics()
        regime_stats = self.get_regime_profitability()
        transitions = self.get_regime_transitions()
        cooldowns = self.get_cooldown_analytics()
        
        report = []
        report.append("==================================================")
        report.append("              PERFORMANCE ANALYTICS REPORT")
        report.append("==================================================")
        report.append(f"Total Trades Logged    : {metrics['total_trades']}")
        report.append(f"Win Rate (Closed)      : {metrics['win_rate'] * 100:.2f}%")
        report.append(f"Profit Factor          : {metrics['profit_factor']:.2f}")
        report.append(f"Expectancy             : ${metrics['expectancy']:.2f}")
        report.append(f"Max Drawdown           : {metrics['max_drawdown'] * 100:.2f}%")
        report.append(f"Sharpe Ratio (Annual)  : {metrics['sharpe_ratio']:.2f}")
        report.append(f"Total PnL (Closed)     : ${metrics['total_pnl']:.2f}")
        report.append("--------------------------------------------------")
        report.append("Regime Profitability Breakdown:")
        if regime_stats:
            for regime, stats in regime_stats.items():
                report.append(f"  {regime:<10} | Trades: {stats['total_trades']:<3} | PnL: ${stats['total_pnl']:<7.2f} | Win Rate: {stats['win_rate']*100:.1f}%")
        else:
            report.append("  No completed trades recorded per regime.")
        report.append("--------------------------------------------------")
        report.append("Regime Transition Matrix (Frequencies):")
        if transitions:
            for (from_r, to_r), count in sorted(transitions.items(), key=lambda x: -x[1]):
                report.append(f"  {from_r:<10} -> {to_r:<10} : {count} times")
        else:
            report.append("  No transition data available.")
        report.append("--------------------------------------------------")
        report.append("Risk Filter & Cooldown Effectiveness:")
        report.append(f"  Trades blocked by Cooldown filters     : {cooldowns['cooldown_rejections']}")
        report.append(f"  Trades blocked by Consecutive Loss cap: {cooldowns['consecutive_loss_rejections']}")
        report.append("==================================================")
        return "\n".join(report)

if __name__ == "__main__":
    analytics = PerformanceAnalytics("data/trading_system.db")
    print(analytics.generate_report())
