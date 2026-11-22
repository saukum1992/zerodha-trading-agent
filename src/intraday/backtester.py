from dataclasses import dataclass
from datetime import time as dtime
from typing import Any

import pandas as pd

from src.common.indicators import (
    calculate_atr,
    calculate_indian_market_charges,
    calculate_vwap,
)
from src.intraday.base_strategy import BaseStrategy


@dataclass
class Trade:
    symbol: str
    entry_date: Any
    exit_date: Any
    entry_price: float
    exit_price: float
    quantity: int
    gross_pnl: float
    charges: float
    net_pnl: float
    return_pct: float
    reason: str
    planned_risk: float = 0.0
    r_multiple: float = 0.0

    @property
    def pnl(self) -> float:
        """Alias for backwards compatibility with reporting code expecting t.pnl."""
        return self.net_pnl


class IntradayBacktester:
    """
    True 15-Minute Intraday Backtester matching live TradingAgent execution:
      - 15m candle bar stepping
      - Time window entry constraints (09:45 to 14:15 IST)
      - Midday chop blackout (11:30 to 13:15 IST)
      - Dynamic ATR stop-loss (1.2x ATR) and profit target (2.0x ATR)
      - Dynamic ATR trailing stop & breakeven lock
      - Time stop (stagnation exit: 6 bars / 90 mins without +0.4x ATR progress)
      - Mandatory 15:15 IST MIS auto square-off (zero overnight holding)
      - Realistic slippage modeling (0.05% per side)
      - Exact statutory Indian equity charges (STT, Zerodha brokerage, GST, stamp, SEBI)
    """

    def __init__(
        self,
        strategy: BaseStrategy,
        initial_capital: float = 100_000.0,
        max_open_positions: int = 3,
        mis_leverage_multiplier: float = 2.0,
        slippage_pct: float = 0.0005,  # 0.05% slippage each side
        atr_sl_multiplier: float = 1.2,
        atr_tp_multiplier: float = 2.0,
        use_trailing_sl: bool = True,
        use_time_stop: bool = True,
        use_closed_candles: bool = True,
        entry_start_time: dtime = dtime(9, 45),
        entry_end_time: dtime = dtime(14, 15),
        midday_start_time: dtime = dtime(11, 30),
        midday_end_time: dtime = dtime(13, 15),
        square_off_time: dtime = dtime(15, 15),
    ):
        self.strategy = strategy
        self.initial_capital = initial_capital
        self.max_open_positions = max_open_positions
        self.mis_leverage_multiplier = mis_leverage_multiplier
        self.slippage_pct = slippage_pct
        self.atr_sl_multiplier = atr_sl_multiplier
        self.atr_tp_multiplier = atr_tp_multiplier
        self.use_trailing_sl = use_trailing_sl
        self.use_time_stop = use_time_stop
        self.use_closed_candles = use_closed_candles
        self.entry_start_time = entry_start_time
        self.entry_end_time = entry_end_time
        self.midday_start_time = midday_start_time
        self.midday_end_time = midday_end_time
        self.square_off_time = square_off_time

    def run(self, symbol: str, df: pd.DataFrame) -> dict[str, Any]:
        data = self.strategy.generate_signals(df)
        data["atr"] = calculate_atr(data, period=14)
        data["vwap"] = calculate_vwap(data)

        capital = self.initial_capital
        trades: list[Trade] = []
        equity_curve = [capital]

        in_position = False
        entry_price = 0.0
        entry_date = None
        quantity = 0
        stop_loss_price = 0.0
        target_price = 0.0
        peak_price = 0.0
        bars_held = 0
        planned_risk = 0.0
        current_atr = 0.0

        n = len(data)
        for i in range(n):
            current_dt = data.index[i]
            bar_time = current_dt.time() if hasattr(current_dt, "time") else dtime(12, 0)
            high_price = float(data["High"].iloc[i])
            low_price = float(data["Low"].iloc[i])
            close_price = float(data["Close"].iloc[i])
            open_price = float(data["Open"].iloc[i])
            prev_signal = int(data["signal"].iloc[i - 1]) if (i >= 1 and "signal" in data) else 0

            # Determine whether this is an intraday EOD bar (15:15 or last candle of day)
            is_last_bar_of_day = (
                (i == n - 1)
                or (
                    hasattr(current_dt, "date")
                    and hasattr(data.index[i + 1], "date")
                    and data.index[i + 1].date() != current_dt.date()
                )
                or (bar_time >= self.square_off_time)
            )

            if in_position:
                exit_trade = False
                exit_reason = ""
                exit_price = 0.0

                # Priority A: Strategy Bearish Exit Signal from previous closed bar (i-1)
                if self.use_closed_candles and prev_signal == -1:
                    exit_trade = True
                    exit_reason = "Strategy Exit Signal"
                    exit_price = open_price * (1.0 - self.slippage_pct)

                # Priority B: Stop-Loss Hit (check SL before target, using SL set from i-1 peak)
                elif low_price <= stop_loss_price:
                    exit_trade = True
                    exit_reason = "Stop Loss Hit"
                    # Model gap-down below stop loss
                    fill_base = min(open_price, stop_loss_price)
                    exit_price = fill_base * (1.0 - self.slippage_pct)

                # Priority C: Profit Target Hit
                elif high_price >= target_price:
                    exit_trade = True
                    exit_reason = "Target Hit (Profit)"
                    exit_price = target_price * (1.0 - self.slippage_pct)

                # Priority D: Time Stop (Stagnation Exit: 6 bars / 90 mins without +0.4x ATR)
                elif (
                    self.use_time_stop
                    and bars_held >= 6
                    and (peak_price - entry_price) < (0.4 * current_atr)
                ):
                    exit_trade = True
                    exit_reason = "Time Stop (Stagnation: 90m without +0.4x ATR)"
                    exit_price = close_price * (1.0 - self.slippage_pct)

                # Priority E: Mandatory 15:15 MIS Auto Square-off
                elif is_last_bar_of_day:
                    exit_trade = True
                    exit_reason = "15:15 PM Intraday MIS Square-Off"
                    exit_price = close_price * (1.0 - self.slippage_pct)

                # Priority F: Intraday bar signal exit (if closed candles disabled)
                elif (
                    not self.use_closed_candles
                    and "signal" in data
                    and int(data["signal"].iloc[i]) == -1
                ):
                    exit_trade = True
                    exit_reason = "Strategy Exit Signal"
                    exit_price = close_price * (1.0 - self.slippage_pct)

                if exit_trade:
                    charges_dict = calculate_indian_market_charges(
                        entry_price, exit_price, quantity
                    )
                    charges = charges_dict["total_charges"]
                    gross_pnl = (exit_price - entry_price) * quantity
                    net_pnl = gross_pnl - charges
                    return_pct = ((exit_price - entry_price) / entry_price) * 100.0
                    r_multiple = round(net_pnl / planned_risk, 2) if planned_risk > 0 else 0.0

                    capital += net_pnl
                    trades.append(
                        Trade(
                            symbol=symbol,
                            entry_date=entry_date,
                            exit_date=current_dt,
                            entry_price=round(entry_price, 2),
                            exit_price=round(exit_price, 2),
                            quantity=quantity,
                            gross_pnl=round(gross_pnl, 2),
                            charges=round(charges, 2),
                            net_pnl=round(net_pnl, 2),
                            return_pct=round(return_pct, 2),
                            reason=exit_reason,
                            planned_risk=round(planned_risk, 2),
                            r_multiple=r_multiple,
                        )
                    )
                    in_position = False
                else:
                    # No exit occurred on bar i: update bars held, peak price and trailing stop for NEXT bar (i+1)
                    bars_held += 1
                    peak_price = max(peak_price, high_price)
                    profit_in_atr = (
                        (peak_price - entry_price) / current_atr if current_atr > 0 else 0.0
                    )
                    if self.use_trailing_sl and profit_in_atr >= 1.0:
                        trailed_sl = max(entry_price, round(peak_price - (1.0 * current_atr), 2))
                        if trailed_sl > stop_loss_price:
                            stop_loss_price = trailed_sl

            if not in_position and not is_last_bar_of_day:
                # Check Entry Window constraints:
                within_window = self.entry_start_time <= bar_time <= self.entry_end_time
                in_blackout = self.midday_start_time <= bar_time <= self.midday_end_time

                if within_window and not in_blackout and i >= 1:
                    trigger_signal = (
                        prev_signal if self.use_closed_candles else int(data["signal"].iloc[i])
                    )

                    if trigger_signal == 1:
                        # Use ATR and Close from bar i-1 (strictly closed candle)
                        raw_atr = (
                            data["atr"].iloc[i - 1]
                            if self.use_closed_candles
                            else data["atr"].iloc[i]
                        )
                        prev_c = (
                            float(data["Close"].iloc[i - 1])
                            if self.use_closed_candles
                            else close_price
                        )
                        current_atr = (
                            float(raw_atr)
                            if (not pd.isna(raw_atr) and raw_atr > 0)
                            else (prev_c * 0.015)
                        )

                        # MIS Position Sizing:
                        slot_capital = capital / self.max_open_positions
                        buying_power = slot_capital * self.mis_leverage_multiplier
                        # Fill entry at open[i] * (1 + slippage)
                        entry_price = open_price * (1.0 + self.slippage_pct)

                        sl_distance = max(entry_price * 0.005, self.atr_sl_multiplier * current_atr)
                        stop_loss_price = round(entry_price - sl_distance, 2)
                        target_price = round(
                            entry_price + (self.atr_tp_multiplier * current_atr), 2
                        )

                        quantity = max(1, int(buying_power / entry_price))
                        planned_risk = sl_distance * quantity

                        entry_date = current_dt
                        bars_held = 1
                        in_position = True

                        # Check intra-bar exit on the entry bar itself (low hit SL or high hit target)
                        exit_entry_bar = False
                        exit_reason = ""
                        exit_price = 0.0

                        if low_price <= stop_loss_price:
                            exit_entry_bar = True
                            exit_reason = "Stop Loss Hit"
                            fill_base = min(open_price, stop_loss_price)
                            exit_price = fill_base * (1.0 - self.slippage_pct)
                        elif high_price >= target_price:
                            exit_entry_bar = True
                            exit_reason = "Target Hit (Profit)"
                            exit_price = target_price * (1.0 - self.slippage_pct)
                        else:
                            # Position survives entry bar: establish initial peak for next bar
                            peak_price = max(entry_price, high_price)
                            profit_in_atr = (
                                (peak_price - entry_price) / current_atr if current_atr > 0 else 0.0
                            )
                            if self.use_trailing_sl and profit_in_atr >= 1.0:
                                trailed_sl = max(
                                    entry_price, round(peak_price - (1.0 * current_atr), 2)
                                )
                                if trailed_sl > stop_loss_price:
                                    stop_loss_price = trailed_sl

                        if exit_entry_bar:
                            charges_dict = calculate_indian_market_charges(
                                entry_price, exit_price, quantity
                            )
                            charges = charges_dict["total_charges"]
                            gross_pnl = (exit_price - entry_price) * quantity
                            net_pnl = gross_pnl - charges
                            return_pct = ((exit_price - entry_price) / entry_price) * 100.0
                            r_multiple = (
                                round(net_pnl / planned_risk, 2) if planned_risk > 0 else 0.0
                            )

                            capital += net_pnl
                            trades.append(
                                Trade(
                                    symbol=symbol,
                                    entry_date=entry_date,
                                    exit_date=current_dt,
                                    entry_price=round(entry_price, 2),
                                    exit_price=round(exit_price, 2),
                                    quantity=quantity,
                                    gross_pnl=round(gross_pnl, 2),
                                    charges=round(charges, 2),
                                    net_pnl=round(net_pnl, 2),
                                    return_pct=round(return_pct, 2),
                                    reason=exit_reason,
                                    planned_risk=round(planned_risk, 2),
                                    r_multiple=r_multiple,
                                )
                            )
                            in_position = False

            equity_curve.append(capital)

        # Performance Analytics
        total_net_pnl = capital - self.initial_capital
        total_gross_pnl = sum(t.gross_pnl for t in trades)
        total_charges = sum(t.charges for t in trades)
        roi_pct = (total_net_pnl / self.initial_capital) * 100.0

        winning_trades = [t for t in trades if t.net_pnl > 0]
        losing_trades = [t for t in trades if t.net_pnl <= 0]
        win_rate = (len(winning_trades) / len(trades) * 100.0) if trades else 0.0

        gross_profit = sum(t.gross_pnl for t in winning_trades)
        gross_loss = abs(sum(t.gross_pnl for t in losing_trades))
        profit_factor = (
            (gross_profit / gross_loss)
            if gross_loss > 0
            else (gross_profit if gross_profit > 0 else 0.0)
        )

        equity_series = pd.Series(equity_curve)
        peak = equity_series.cummax()
        drawdown = (equity_series - peak) / peak
        max_drawdown = abs(float(drawdown.min())) * 100.0

        return {
            "strategy": self.strategy.name,
            "symbol": symbol,
            "initial_capital": self.initial_capital,
            "final_capital": round(capital, 2),
            "gross_pnl": round(total_gross_pnl, 2),
            "total_charges": round(total_charges, 2),
            "total_pnl": round(total_net_pnl, 2),
            "roi_pct": round(roi_pct, 2),
            "total_trades": len(trades),
            "winning_trades": len(winning_trades),
            "losing_trades": len(losing_trades),
            "win_rate": round(win_rate, 2),
            "profit_factor": round(profit_factor, 2),
            "max_drawdown_pct": round(max_drawdown, 2),
            "trades": trades,
        }


# Maintain Backtester as alias for backward compatibility
Backtester = IntradayBacktester
