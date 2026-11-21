import time
import json
import argparse
from pathlib import Path
from datetime import datetime, time as dtime
from typing import List, Dict, Any
import pytz

from src import config
from src.auth import get_kite_client
from src.strategy.data_loader import get_historical_candles
from src.strategy.strategies import (
    RSIMeanReversionStrategy, 
    SuperTrendStrategy, 
    EMACrossoverStrategy, 
    EnsembleMultiStrategy
)
from src.execution.order_manager import OrderManager
from src.news.news_fetcher import fetch_stock_news

IST = pytz.timezone("Asia/Kolkata")
MARKET_OPEN = dtime(9, 15)
MARKET_CLOSE = dtime(15, 30)
INTRADAY_SQUARE_OFF = dtime(15, 15)

TRADES_LOG_FILE = Path(__file__).resolve().parent.parent / "data" / "paper_trades.json"
POSITIONS_LOG_FILE = Path(__file__).resolve().parent.parent / "data" / "active_positions.json"
TRADES_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)

class TradingAgent:
    """
    Autonomous Trading Agent that monitors a watchlist, runs strategy analysis,
    and executes trades according to risk limits.
    """
    def __init__(
        self,
        strategy_name: str = "ensemble",
        watchlist: List[str] = None,
        mode: str = config.TRADING_MODE,
        interval: str = "15m",
        period: str = "1mo",
        use_news_filter: bool = config.USE_NEWS_FILTER
    ):
        self.mode = mode.upper()
        self.watchlist = watchlist or config.load_watchlist_from_file()
        self.interval = interval
        self.period = period
        self.use_news_filter = use_news_filter
        self.order_manager = OrderManager(mode=self.mode)
        
        # Select strategy
        strat_key = strategy_name.lower().strip()
        if strat_key == "supertrend":
            self.strategy = SuperTrendStrategy(period=10, multiplier=3.0)
        elif strat_key == "ema":
            self.strategy = EMACrossoverStrategy(fast_period=9, slow_period=21)
        elif strat_key == "rsi":
            self.strategy = RSIMeanReversionStrategy(period=14, oversold=30.0, overbought=70.0)
        else:
            # Default: Run all strategies together in consensus
            self.strategy = EnsembleMultiStrategy()

        # Persistent tracking of active positions opened by this agent
        self.active_positions: Dict[str, Dict[str, Any]] = self._load_active_positions()

    def _load_active_positions(self) -> Dict[str, Any]:
        if POSITIONS_LOG_FILE.exists():
            try:
                with open(POSITIONS_LOG_FILE, "r") as f:
                    return json.load(f)
            except Exception:
                return {}
        return {}

    def _save_active_positions(self):
        with open(POSITIONS_LOG_FILE, "w") as f:
            json.dump(self.active_positions, f, indent=2, default=str)

    def _record_closed_trade(self, trade_record: Dict[str, Any]):
        """Persists completed roundtrip trade into data/paper_trades.json."""
        trades = []
        if TRADES_LOG_FILE.exists():
            try:
                with open(TRADES_LOG_FILE, "r") as f:
                    trades = json.load(f)
            except Exception:
                trades = []
        trades.append(trade_record)
        with open(TRADES_LOG_FILE, "w") as f:
            json.dump(trades, f, indent=2, default=str)
        print(f"💾 [Trade Logged] PnL: INR {trade_record['pnl']:+,.2f} ({trade_record['return_pct']:+,.2f}%)")

    def is_market_open(self) -> bool:
        """Checks if current time in IST is within trading hours (Mon-Fri 9:15-15:30)."""
        now = datetime.now(IST)
        # Monday is 0, Sunday is 6
        if now.weekday() >= 5:
            return False
        current_time = now.time()
        return MARKET_OPEN <= current_time <= MARKET_CLOSE

    def should_square_off(self) -> bool:
        """Checks if it is past intraday cutoff (3:15 PM IST)."""
        now = datetime.now(IST)
        return now.time() >= INTRADAY_SQUARE_OFF

    def scan_watchlist(self, with_news: bool = True) -> List[Dict[str, Any]]:
        """
        Scans all symbols in the watchlist and evaluates strategy signals.
        Defaults to including real-time news sentiment.
        """
        signals = []
        print("\n" + "=" * 65)
        print(f"🔍 SCANNING WATCHLIST ({len(self.watchlist)} stocks) | Strategy: {self.strategy.name}")
        print("=" * 65)

        for symbol in self.watchlist:
            try:
                # Fetch recent candles for analysis
                df = get_historical_candles(symbol, period=self.period, interval=self.interval)
                analyzed_df = self.strategy.generate_signals(df)

                latest_candle = analyzed_df.iloc[-1]
                latest_close = float(latest_candle["Close"])
                latest_signal = int(latest_candle["signal"])

                # Determine actionable status
                action = "HOLD"
                if latest_signal == 1:
                    action = "BUY (Bullish)"
                elif latest_signal == -1:
                    action = "SELL / EXIT (Bearish)"

                votes_tag = ""
                if "buy_votes" in latest_candle:
                    bv = int(latest_candle["buy_votes"])
                    sv = int(latest_candle["sell_votes"])
                    if latest_signal == 1:
                        votes_tag = f"[{bv}/3 Strategies: BUY]"
                    elif latest_signal == -1:
                        votes_tag = f"[{sv}/3 Strategies: SELL]"
                    else:
                        votes_tag = f"[{bv} Buy, {sv} Sell: HOLD]"

                news_sentiment = "N/A"
                if with_news:
                    try:
                        news_data = fetch_stock_news(symbol, limit=2)
                        news_sentiment = news_data["sentiment_summary"]["overall_label"]
                    except Exception:
                        news_sentiment = "ERROR"

                signals.append({
                    "symbol": symbol,
                    "price": round(latest_close, 2),
                    "signal": latest_signal,
                    "action": action,
                    "news_sentiment": news_sentiment,
                    "votes_tag": votes_tag
                })

                if with_news:
                    if votes_tag:
                        print(f" • {symbol:<12} | Price: ₹{latest_close:>8.2f} | Consensus: {action:<18} {votes_tag:<24} | News: {news_sentiment}")
                    else:
                        print(f" • {symbol:<12} | Price: ₹{latest_close:>8.2f} | Signal: {action:<20} | News: {news_sentiment}")
                else:
                    print(f" • {symbol:<12} | Price: ₹{latest_close:>8.2f} | Signal: {action} {votes_tag}")

            except Exception as e:
                print(f" • {symbol:<12} | Error fetching data: {e}")

        return signals

    def evaluate_and_trade(self, signals: List[Dict[str, Any]]):
        """
        Executes orders based on signals and current position status.
        """
        for item in signals:
            symbol = item["symbol"]
            price = item["price"]
            signal = item["signal"]

            # Scenario A: BUY signal and no open position in this stock
            if signal == 1 and symbol not in self.active_positions:
                news_sentiment = item.get("news_sentiment", "NEUTRAL")
                
                # NEWS FILTER GATE: Block BUY orders if news sentiment is BEARISH
                if self.use_news_filter and news_sentiment == "BEARISH":
                    print(f"\n🚫 [NEWS FILTER VETO] Technical BUY signal for {symbol} BLOCKED because news sentiment is BEARISH.")
                    continue

                # Calculate Stop-Loss (3% below price)
                stop_loss = round(price * 0.97, 2)
                target = round(price * 1.06, 2)
                
                # Position sizing based on MAX_RISK_PER_TRADE
                risk_per_share = price - stop_loss
                qty = max(1, int(config.MAX_RISK_PER_TRADE / risk_per_share))

                print(f"\n[Agent Action] BUY signal for {symbol} confirmed ({news_sentiment} news). Placing order for {qty} shares...")
                order_result = self.order_manager.place_order(
                    symbol=symbol,
                    transaction_type="BUY",
                    quantity=qty,
                    order_type="MARKET",
                    price=price,
                    product="MIS",
                    stop_loss_price=stop_loss
                )

                if order_result.get("status") == "success":
                    self.active_positions[symbol] = {
                        "entry_time": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
                        "entry_price": price,
                        "quantity": qty,
                        "stop_loss": stop_loss,
                        "target": target,
                        "order_id": order_result.get("order_id")
                    }
                    self._save_active_positions()

            # Scenario B: Currently holding stock -> check for exit signal or SL/TP
            elif symbol in self.active_positions:
                pos = self.active_positions[symbol]
                qty = pos["quantity"]
                entry = pos["entry_price"]
                sl = pos["stop_loss"]
                tp = pos["target"]

                should_exit = False
                exit_reason = ""

                if price <= sl:
                    should_exit = True
                    exit_reason = f"Stop-Loss Hit (Price: ₹{price} <= SL: ₹{sl})"
                elif price >= tp:
                    should_exit = True
                    exit_reason = f"Target Hit (Price: ₹{price} >= TP: ₹{tp})"
                elif signal == -1:
                    should_exit = True
                    exit_reason = "Strategy Exit Signal (Bearish)"

                if should_exit:
                    print(f"\n[Agent Action] Exiting {symbol}: {exit_reason}")
                    exit_result = self.order_manager.place_order(
                        symbol=symbol,
                        transaction_type="SELL",
                        quantity=qty,
                        order_type="MARKET",
                        price=price,
                        product="MIS"
                    )
                    if exit_result.get("status") == "success":
                        # Record completed trade
                        entry_date = pos.get("entry_time", datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"))
                        pnl = round((price - entry) * qty, 2)
                        ret_pct = round(((price - entry) / entry) * 100, 2)

                        trade_record = {
                            "symbol": symbol,
                            "entry_time": entry_date,
                            "exit_time": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
                            "quantity": qty,
                            "entry_price": entry,
                            "exit_price": price,
                            "pnl": pnl,
                            "return_pct": ret_pct,
                            "exit_reason": exit_reason,
                            "mode": self.mode
                        }
                        self._record_closed_trade(trade_record)
                        del self.active_positions[symbol]
                        self._save_active_positions()

    def run_cycle(self, ignore_hours: bool = False):
        """Runs a single decision cycle."""
        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        print(f"\n[{now_str}] Agent Cycle Started (Mode: {self.mode})")

        # Check market hours unless overridden
        if not ignore_hours and not self.is_market_open():
            print("[Clock] Indian Stock Market is currently CLOSED.")
            print("        Operating Hours: Monday-Friday 9:15 AM to 3:30 PM IST.")
            return

        # Check intraday square-off time
        if not ignore_hours and self.should_square_off():
            print("[Clock] 3:15 PM reached. Squaring off all open intraday positions...")
            self.order_manager.square_off_all_mis()
            return

        # Scan and trade
        signals = self.scan_watchlist(with_news=self.use_news_filter)
        self.evaluate_and_trade(signals)

    def run_continuous_loop(self, poll_interval_seconds: int = 60, ignore_hours: bool = False):
        """Runs the agent in a continuous automated loop."""
        print(f"\n🚀 STARTING TRADING AGENT IN CONTINUOUS MODE")
        print(f"Mode: {self.mode} | Poll Interval: {poll_interval_seconds}s | Strategy: {self.strategy.name}")
        print("Press Ctrl+C to stop.\n")

        try:
            while True:
                self.run_cycle(ignore_hours=ignore_hours)
                time.sleep(poll_interval_seconds)
        except KeyboardInterrupt:
            print("\n[Agent] Stopped by user.")
