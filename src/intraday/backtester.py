from dataclasses import dataclass
from typing import Any

import pandas as pd

from src.intraday.base_strategy import BaseStrategy


@dataclass
class Trade:
    symbol: str
    entry_date: Any
    exit_date: Any
    entry_price: float
    exit_price: float
    quantity: int
    pnl: float
    return_pct: float
    reason: str


class Backtester:
    def __init__(
        self,
        strategy: BaseStrategy,
        initial_capital: float = 100_000.0,
        risk_per_trade_pct: float = 0.02,  # Risk 2% of capital per trade
        stop_loss_pct: float = 0.03,  # 3% stop loss
        target_pct: float = 0.06,  # 6% profit target (1:2 Risk/Reward)
        slippage_brokerage_pct: float = 0.0005,  # 0.05% brokerage/slippage
    ):
        self.strategy = strategy
        self.initial_capital = initial_capital
        self.risk_per_trade_pct = risk_per_trade_pct
        self.stop_loss_pct = stop_loss_pct
        self.target_pct = target_pct
        self.slippage_brokerage_pct = slippage_brokerage_pct

    def run(self, symbol: str, df: pd.DataFrame) -> dict[str, Any]:
        data = self.strategy.generate_signals(df)

        capital = self.initial_capital
        trades: list[Trade] = []
        equity_curve = [capital]
        in_position = False
        entry_price = 0.0
        entry_date = None
        quantity = 0

        for i in range(len(data)):
            current_date = data.index[i]
            close_price = data["Close"].iloc[i]
            signal = data["signal"].iloc[i]

            if not in_position:
                # Check for BUY signal (signal == 1)
                if signal == 1:
                    # Position sizing: risk 2% of capital on 3% SL
                    risk_amount = capital * self.risk_per_trade_pct
                    sl_distance = close_price * self.stop_loss_pct
                    quantity = max(1, int(risk_amount / sl_distance))

                    # Ensure position doesn't exceed total capital
                    if quantity * close_price > capital:
                        quantity = max(1, int(capital / close_price))

                    entry_price = close_price * (1 + self.slippage_brokerage_pct)
                    entry_date = current_date
                    in_position = True
            else:
                # Currently holding position: Check SL, TP, or Exit Signal
                stop_loss_price = entry_price * (1 - self.stop_loss_pct)
                target_price = entry_price * (1 + self.target_pct)

                exit_trade = False
                exit_reason = ""
                exit_price = 0.0

                if close_price <= stop_loss_price:
                    exit_trade = True
                    exit_reason = "Stop Loss Hit"
                    exit_price = stop_loss_price * (1 - self.slippage_brokerage_pct)
                elif close_price >= target_price:
                    exit_trade = True
                    exit_reason = "Target Hit (Profit)"
                    exit_price = target_price * (1 - self.slippage_brokerage_pct)
                elif signal == -1:
                    exit_trade = True
                    exit_reason = "Strategy Exit Signal"
                    exit_price = close_price * (1 - self.slippage_brokerage_pct)

                if exit_trade:
                    pnl = (exit_price - entry_price) * quantity
                    return_pct = ((exit_price - entry_price) / entry_price) * 100
                    capital += pnl

                    trades.append(
                        Trade(
                            symbol=symbol,
                            entry_date=entry_date,
                            exit_date=current_date,
                            entry_price=round(entry_price, 2),
                            exit_price=round(exit_price, 2),
                            quantity=quantity,
                            pnl=round(pnl, 2),
                            return_pct=round(return_pct, 2),
                            reason=exit_reason,
                        )
                    )
                    in_position = False

            equity_curve.append(capital)

        # Performance Metrics
        total_pnl = capital - self.initial_capital
        roi_pct = (total_pnl / self.initial_capital) * 100

        winning_trades = [t for t in trades if t.pnl > 0]
        losing_trades = [t for t in trades if t.pnl <= 0]
        win_rate = (len(winning_trades) / len(trades) * 100) if trades else 0.0

        gross_profit = sum(t.pnl for t in winning_trades)
        gross_loss = abs(sum(t.pnl for t in losing_trades))
        profit_factor = (
            (gross_profit / gross_loss)
            if gross_loss > 0
            else (gross_profit if gross_profit > 0 else 0.0)
        )

        # Max Drawdown
        equity_series = pd.Series(equity_curve)
        peak = equity_series.cummax()
        drawdown = (equity_series - peak) / peak
        max_drawdown = abs(drawdown.min()) * 100

        return {
            "strategy": self.strategy.name,
            "symbol": symbol,
            "initial_capital": self.initial_capital,
            "final_capital": round(capital, 2),
            "total_pnl": round(total_pnl, 2),
            "roi_pct": round(roi_pct, 2),
            "total_trades": len(trades),
            "win_rate": round(win_rate, 2),
            "profit_factor": round(profit_factor, 2),
            "max_drawdown_pct": round(max_drawdown, 2),
            "trades": trades,
        }
