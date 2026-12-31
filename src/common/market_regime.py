import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from src.common import config
from src.common.atomic_io import atomic_write_json
from src.common.auth import get_kite_client
from src.common.data_loader import get_historical_candles
from src.common.events import check_macro_event_regime

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
FII_DII_CACHE_FILE = DATA_DIR / "fii_dii_flows_cache.json"


def get_fii_dii_flows(force_refresh: bool = False) -> dict[str, Any]:
    """
    Fetches latest Foreign Institutional Investor (FII) & Domestic Institutional
    Investor (DII) cash market net flows directly from official NSE API.
    Cites authoritative source, timestamps data, and strictly FAILS CLOSED
    if the external exchange feed is unavailable and no fresh verified cache exists.
    """
    import requests

    now_dt = datetime.now()

    # 1. Check local cache freshness (max 3 days to accommodate weekends / holidays)
    if not force_refresh and FII_DII_CACHE_FILE.exists():
        try:
            with open(FII_DII_CACHE_FILE, encoding="utf-8") as f:
                cached = json.load(f)
                if cached.get("status") == "VALID" and cached.get("source"):
                    cache_date_str = cached.get("date")
                    if cache_date_str:
                        # Format in NSE response: "20-Nov-2026" or "2026-11-20"
                        try:
                            cache_date = datetime.strptime(cache_date_str, "%d-%b-%Y").date()
                        except Exception:
                            cache_date = datetime.strptime(cache_date_str, "%Y-%m-%d").date()

                        if (date.today() - cache_date).days <= 4:
                            return cached
        except Exception:
            pass

    # 2. Authoritative Exchange Fetch from official NSE API
    session = requests.Session()
    try:
        session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "en-US,en;q=0.9",
                "Accept": "application/json, text/plain, */*",
            }
        )
        # Prime session cookies with base URL
        session.get("https://www.nseindia.com", timeout=6)
        resp = session.get("https://www.nseindia.com/api/fiidiiTradeReact", timeout=6)

        if resp.status_code == 200:
            raw_data = resp.json()
            if isinstance(raw_data, list) and len(raw_data) >= 2:
                fii_net = 0.0
                dii_net = 0.0
                exchange_date = ""

                for row in raw_data:
                    cat = str(row.get("category", "")).upper()
                    net_str = str(row.get("netValue", "0")).replace(",", "").strip()
                    row_date = row.get("date", "")
                    if row_date:
                        exchange_date = row_date

                    try:
                        net_val = float(net_str)
                    except ValueError:
                        net_val = 0.0

                    if "FII" in cat or "FPI" in cat:
                        fii_net = net_val
                    elif "DII" in cat:
                        dii_net = net_val

                net_inst = round(fii_net + dii_net, 2)
                if net_inst > 500.0:
                    bias = "BULLISH"
                elif net_inst < -1500.0:
                    bias = "BEARISH"
                else:
                    bias = "NEUTRAL"

                flow_record = {
                    "status": "VALID",
                    "source": "NSE_OFFICIAL_API (https://www.nseindia.com/api/fiidiiTradeReact)",
                    "timestamp": now_dt.isoformat(),
                    "date": exchange_date,
                    "fii_net_cr": fii_net,
                    "dii_net_cr": dii_net,
                    "net_institutional_cr": net_inst,
                    "bias": bias,
                    "reason": f"Authoritative NSE Participant Activity ({exchange_date})",
                }

                try:
                    atomic_write_json(FII_DII_CACHE_FILE, flow_record)
                except Exception:
                    pass

                return flow_record
    except Exception as e:
        print(f"[Warning] Failed to fetch authoritative FII/DII flow from NSE: {e}")
    finally:
        try:
            session.close()
        except Exception:
            pass

    # 3. Fail-Closed Fallback (Strictly NO fabricated placeholder data)
    return {
        "status": "FAILED",
        "source": None,
        "timestamp": now_dt.isoformat(),
        "date": None,
        "fii_net_cr": 0.0,
        "dii_net_cr": 0.0,
        "net_institutional_cr": 0.0,
        "bias": "UNKNOWN",
        "reason": "Authoritative FII/DII institutional flow feed unavailable from NSE. Failing closed.",
    }


class MarketRegimeDetector:
    """
    Macro Market Regime Detector & Volatility Governor.
    Sourced directly from Zerodha Kite Connect:
      1. NIFTY 50 (Token: 256265) on 15m candles:
         - EMA 9 & EMA 21 Trend alignment
         - Opening Gap-% analysis (vetoes aggressive longs on severe gap-down days)
         - Macro events blackout / scaling (RBI MPC, Budget, Monthly Expiry)
      2. India VIX (Token: 264969):
         - Volatility governor scaling budget when VIX > 22.0
    """

    def __init__(
        self,
        benchmark_symbol: str = "NIFTY 50",
        vix_symbol: str = "INDIA VIX",
        mode: str | None = None,
    ):
        self.benchmark_symbol = benchmark_symbol
        self.vix_symbol = vix_symbol
        self.mode = (
            str(mode).upper()
            if mode is not None
            else getattr(config, "TRADING_MODE", "PAPER").upper()
        )
        self._kite = None

    def _get_kite(self):
        if self.mode == "LIVE":
            try:
                self._kite = get_kite_client()
            except Exception:
                self._kite = None
        return self._kite

    def get_vix(self) -> float:
        """
        Fetches latest India VIX value directly from Zerodha Kite quote or candles.
        """
        kite = self._get_kite()
        if kite:
            try:
                q: Any = kite.quote(["NSE:INDIA VIX"])
                if isinstance(q, dict) and "NSE:INDIA VIX" in q:
                    vix_quote = q["NSE:INDIA VIX"].get("last_price", 0.0)
                    if vix_quote > 0:
                        return round(float(vix_quote), 2)
            except Exception:
                try:
                    if hasattr(kite, "reqsession") and kite.reqsession:
                        kite.reqsession.close()
                except Exception:
                    pass

        try:
            vix_df = get_historical_candles(self.vix_symbol, period="5d", interval="15m")
            if not vix_df.empty:
                return round(float(vix_df["Close"].iloc[-1]), 2)
        except Exception:
            pass
        return 0.0

    def detect_regime(self, mode: str | None = None, timeframe: str = "15m") -> dict[str, Any]:
        """
        Evaluates current macro trend of NIFTY 50, Opening Gap, India VIX, and Event Blackouts.
        Supports both intraday timeframe ('15m') and swing macro timeframe ('1d').
        Enforces strict fail-closed policy on unknown VIX or stale index data in LIVE mode.
        """
        target_mode = (str(mode) if mode is not None else self.mode).upper()
        vix_val = self.get_vix() if config.USE_VIX_GOVERNOR else 0.0
        vix_unknown = bool(vix_val <= 0.0 and config.USE_VIX_GOVERNOR)
        vix_high = bool(vix_val > config.VIX_THRESHOLD) if vix_val > 0 else False

        # Fail-closed policy for unknown VIX in LIVE mode
        if vix_unknown and target_mode == "LIVE":
            reason_msg = "🛑 India VIX feed unavailable/unknown in LIVE mode. Failing closed to prevent unquantified risk."
            return {
                "regime": "UNKNOWN VIX (FAIL-CLOSED)",
                "price": 0.0,
                "change_pct": 0.0,
                "gap_pct": 0.0,
                "allow_longs": False,
                "vix": 0.0,
                "vix_high": False,
                "vix_unknown": True,
                "event_multiplier": 0.0,
                "reason": reason_msg,
                "description": reason_msg,
            }

        # Macro event check (RBI MPC, Union Budget, Monthly F&O Expiry)
        event_info = check_macro_event_regime()
        if event_info["is_blackout"]:
            reason_msg = f"🛑 {event_info['reason']}"
            return {
                "regime": "BLACKOUT",
                "price": 0.0,
                "change_pct": 0.0,
                "gap_pct": 0.0,
                "allow_longs": False,
                "vix": vix_val,
                "vix_high": vix_high,
                "vix_unknown": vix_unknown,
                "event_multiplier": 0.0,
                "reason": reason_msg,
                "description": reason_msg,
            }

        # Authoritative FII/DII Institutional Flow Gatekeeper
        flows = get_fii_dii_flows()
        if config.USE_FII_DII_FLOW and flows.get("status") == "FAILED" and target_mode == "LIVE":
            reason_msg = "🛑 Authoritative FII/DII flow feed unavailable in LIVE mode. Failing closed to protect capital."
            return {
                "regime": "FAILED FLOW REGIME (FAIL-CLOSED)",
                "price": 0.0,
                "change_pct": 0.0,
                "gap_pct": 0.0,
                "allow_longs": False,
                "vix": vix_val,
                "vix_high": vix_high,
                "vix_unknown": vix_unknown,
                "fii_dii_flows": flows,
                "event_multiplier": 0.0,
                "reason": reason_msg,
                "description": reason_msg,
            }

        try:
            is_daily = str(timeframe).lower() in ("1d", "day", "daily")
            if is_daily:
                df = get_historical_candles(self.benchmark_symbol, period="1y", interval="1d")
                if df.empty or len(df) < 50:
                    reason_msg = (
                        "Insufficient daily index data for regime calculation (Failing Closed)"
                    )
                    return {
                        "regime": "UNKNOWN (FAIL-CLOSED)",
                        "price": 0.0,
                        "change_pct": 0.0,
                        "gap_pct": 0.0,
                        "allow_longs": False,
                        "vix": vix_val,
                        "vix_high": vix_high,
                        "vix_unknown": vix_unknown,
                        "event_multiplier": 0.0,
                        "reason": reason_msg,
                        "description": reason_msg,
                    }

                latest_close = float(df["Close"].iloc[-1])
                prev_close = float(df["Close"].iloc[-2])
                change_pct = round(((latest_close - prev_close) / prev_close) * 100, 2)

                # Moving averages and 20d annualized realized volatility for swing momentum
                sma200 = float(df["Close"].rolling(min(200, len(df))).mean().iloc[-1])
                ema50 = float(df["Close"].ewm(span=50, adjust=False).mean().iloc[-1])
                ema20 = float(df["Close"].ewm(span=20, adjust=False).mean().iloc[-1])
                vol20_series = df["Close"].pct_change().rolling(20).std() * (252**0.5) * 100.0
                realized_vol_20d = (
                    round(float(vol20_series.iloc[-1]), 2)
                    if not pd.isna(vol20_series.iloc[-1])
                    else 15.0
                )

                regime_mode = str(getattr(config, "SWING_REGIME_MODE", "HYBRID_VOL_SMA200")).upper()
                vol_thresh = float(getattr(config, "SWING_REGIME_VOL_THRESHOLD_PCT", 18.0))
                high_vol_cap = float(getattr(config, "SWING_REGIME_HIGH_VOL_CAP_PCT", 22.0))
                weak_mult = float(getattr(config, "SWING_REGIME_WEAK_SIZE_MULT", 0.50))
                regime_size_mult = 1.0

                if len(df) >= 200:
                    above_sma200_band = latest_close >= (sma200 * 0.98)
                    if regime_mode == "HYBRID_VOL_SMA200":
                        if above_sma200_band:
                            if realized_vol_20d > high_vol_cap:
                                regime = "NEUTRAL (ELEVATED VOL)"
                                allow_longs = True
                                regime_size_mult = weak_mult
                                reason = (
                                    f"NIFTY 50 above 200-SMA band (₹{latest_close:,.2f} >= 98% of ₹{sma200:,.2f}) "
                                    f"but 20d realized vol {realized_vol_20d:.1f}% > {high_vol_cap:.1f}%: scaling size to {weak_mult:.2f}x."
                                )
                            elif latest_close >= ema50 >= sma200:
                                regime = "BULLISH"
                                allow_longs = True
                                reason = (
                                    f"NIFTY 50 in daily Stage-2 bull market (Close ₹{latest_close:,.2f} > "
                                    f"50 EMA ₹{ema50:,.2f} > 200 SMA ₹{sma200:,.2f}, Vol20={realized_vol_20d:.1f}%)"
                                )
                            else:
                                regime = "NEUTRAL"
                                allow_longs = True
                                reason = (
                                    f"NIFTY 50 holding 200-SMA band (₹{latest_close:,.2f}, 200 SMA ₹{sma200:,.2f}, "
                                    f"Vol20={realized_vol_20d:.1f}%). Swing longs permitted."
                                )
                        elif latest_close >= ema50 and realized_vol_20d <= vol_thresh:
                            regime = "HYBRID_RECOVERY"
                            allow_longs = True
                            regime_size_mult = weak_mult
                            reason = (
                                f"NIFTY 50 below 200-SMA band (₹{latest_close:,.2f} < 98% of ₹{sma200:,.2f}) "
                                f"but above 50-EMA (₹{ema50:,.2f}) with calm vol ({realized_vol_20d:.1f}% <= {vol_thresh:.1f}%): "
                                f"permitting {weak_mult:.2f}x swing entries."
                            )
                        else:
                            regime = "BEARISH"
                            allow_longs = False
                            regime_size_mult = 0.0
                            reason = (
                                f"NIFTY 50 in macro downtrend/high-vol (Close ₹{latest_close:,.2f}, "
                                f"50 EMA ₹{ema50:,.2f}, 200 SMA ₹{sma200:,.2f}, Vol20={realized_vol_20d:.1f}%). Long entries vetoed."
                            )
                    elif regime_mode == "REALIZED_VOL":
                        if realized_vol_20d <= vol_thresh:
                            regime = "BULLISH" if latest_close >= sma200 else "NEUTRAL (LOW VOL)"
                            allow_longs = True
                            reason = f"NIFTY 50 20d realized vol {realized_vol_20d:.1f}% <= {vol_thresh:.1f}%. Swing longs permitted."
                        else:
                            regime = "BEARISH (HIGH VOL)"
                            allow_longs = False
                            regime_size_mult = 0.0
                            reason = f"NIFTY 50 20d realized vol {realized_vol_20d:.1f}% > {vol_thresh:.1f}%. Long entries vetoed."
                    elif regime_mode == "HALF_SIZE_WEAK":
                        allow_longs = True
                        if above_sma200_band:
                            regime = "BULLISH" if latest_close >= ema50 >= sma200 else "NEUTRAL"
                            reason = (
                                f"NIFTY 50 above 200-SMA band (₹{latest_close:,.2f}). Full sizing."
                            )
                        else:
                            regime = "NEUTRAL (WEAK)"
                            regime_size_mult = weak_mult
                            reason = f"NIFTY 50 below 200-SMA band (₹{latest_close:,.2f}): scaling size to {weak_mult:.2f}x."
                    else:
                        if latest_close >= ema50 >= sma200:
                            regime = "BULLISH"
                            allow_longs = True
                            reason = f"NIFTY 50 in daily Stage-2 bull market (Close ₹{latest_close:,.2f} > 50 EMA ₹{ema50:,.2f} > 200 SMA ₹{sma200:,.2f})"
                        elif latest_close >= sma200:
                            regime = "NEUTRAL"
                            allow_longs = True
                            reason = f"NIFTY 50 above 200 SMA (₹{sma200:,.2f}) but consolidating near 50 EMA (₹{ema50:,.2f}). Swing longs permitted."
                        else:
                            regime = "BEARISH"
                            allow_longs = False
                            regime_size_mult = 0.0
                            reason = f"NIFTY 50 in macro downtrend (Close ₹{latest_close:,.2f} < 200 SMA ₹{sma200:,.2f}). Long entries vetoed."
                else:
                    if latest_close >= ema50:
                        regime = "BULLISH"
                        allow_longs = True
                        reason = f"NIFTY 50 in uptrend (Close ₹{latest_close:,.2f} >= 50 EMA ₹{ema50:,.2f})"
                    else:
                        regime = "BEARISH"
                        allow_longs = False
                        regime_size_mult = 0.0
                        reason = f"NIFTY 50 in downtrend (Close ₹{latest_close:,.2f} < 50 EMA ₹{ema50:,.2f})"

                if event_info["is_elevated_vol"]:
                    reason += f" | ⚡ {event_info['reason']}"

                if flows.get("bias") == "BEARISH":
                    reason += f" | ⚠️ Institutional Selling Headwind (Net FII/DII: INR {flows.get('net_institutional_cr', 0):+,.0f} Cr)"

                # Soft NIFTY options-chain PCR overlay via kite-cli (cached 5 min, fails open)
                nifty_pcr: float | None = None
                pcr_bias = "UNKNOWN"
                if (
                    bool(getattr(config, "SWING_USE_OPTIONS_PCR", True))
                    and str(getattr(config, "DATA_SOURCE", "zerodha")).lower() == "kite_cli"
                ):
                    import time as _time

                    now_ts = _time.monotonic()
                    cache_ts = float(getattr(self, "_pcr_cache_ts", 0.0))
                    pcr_data = getattr(self, "_pcr_cache_data", None)
                    if pcr_data is None or (now_ts - cache_ts) >= 300.0:
                        from src.common.kite_cli_client import fetch_options_chain_pcr

                        pcr_data = fetch_options_chain_pcr(
                            "NIFTY",
                            strikes=int(getattr(config, "SWING_OPTIONS_PCR_STRIKES", 10)),
                        )
                        self._pcr_cache_ts = now_ts
                        self._pcr_cache_data = pcr_data
                    if isinstance(pcr_data, dict) and pcr_data.get("window_pcr") is not None:
                        nifty_pcr = float(pcr_data["window_pcr"])
                        bear_th = float(
                            getattr(config, "SWING_OPTIONS_PCR_BEARISH_THRESHOLD", 0.65)
                        )
                        if nifty_pcr < bear_th:
                            pcr_bias = "BEARISH"
                            regime_size_mult = round(regime_size_mult * 0.75, 2)
                            reason += f" | 📊 NIFTY PCR={nifty_pcr:.2f} (BEARISH — sizing x0.75)"
                        elif nifty_pcr > 1.40:
                            pcr_bias = "EXTREME_GREED"
                            reason += f" | 📊 NIFTY PCR={nifty_pcr:.2f} (EXTREME_GREED)"
                        elif nifty_pcr >= 1.0:
                            pcr_bias = "BULLISH"
                            reason += f" | 📊 NIFTY PCR={nifty_pcr:.2f} (BULLISH)"
                        else:
                            pcr_bias = "NEUTRAL"
                            reason += f" | 📊 NIFTY PCR={nifty_pcr:.2f} (NEUTRAL)"

                return {
                    "regime": regime,
                    "price": round(latest_close, 2),
                    "change_pct": change_pct,
                    "gap_pct": 0.0,
                    "sma200": round(sma200, 2),
                    "ema50": round(ema50, 2),
                    "ema20": round(ema20, 2),
                    "realized_vol_20d": realized_vol_20d,
                    "regime_size_mult": regime_size_mult,
                    "allow_longs": allow_longs,
                    "vix": vix_val,
                    "vix_high": vix_high,
                    "vix_unknown": vix_unknown,
                    "nifty_pcr": nifty_pcr,
                    "pcr_bias": pcr_bias,
                    "fii_dii_flows": flows,
                    "event_multiplier": event_info["event_multiplier"],
                    "reason": reason,
                    "description": reason,
                }

            df = get_historical_candles(self.benchmark_symbol, period="5d", interval="15m")
            if df.empty or len(df) < 25:
                reason_msg = "Insufficient index data for regime calculation (Failing Closed)"
                return {
                    "regime": "UNKNOWN (FAIL-CLOSED)",
                    "price": 0.0,
                    "change_pct": 0.0,
                    "gap_pct": 0.0,
                    "allow_longs": False,
                    "vix": vix_val,
                    "vix_high": vix_high,
                    "vix_unknown": vix_unknown,
                    "event_multiplier": 0.0,
                    "reason": reason_msg,
                    "description": reason_msg,
                }

            latest_close = float(df["Close"].iloc[-1])
            prev_close = float(df["Close"].iloc[-2])

            # Calculate fast (9) and slow (21) EMAs on NIFTY
            ema9 = df["Close"].ewm(span=9, adjust=False).mean().iloc[-1]
            ema21 = df["Close"].ewm(span=21, adjust=False).mean().iloc[-1]

            # 1-day change %
            change_pct = round(((latest_close - prev_close) / prev_close) * 100, 2)

            # Opening Gap Calculation: Compare today's open vs yesterday's last bar close
            gap_pct = 0.0
            dates = pd.Series([d.date() for d in pd.DatetimeIndex(df.index)], index=df.index)
            today = date.today()
            today_bars = df[dates == today] if today in dates else pd.DataFrame()
            if not today_bars.empty:
                today_open = float(today_bars["Open"].iloc[0])
                prev_bars = df[dates < today]
                if not prev_bars.empty:
                    prev_day_close = float(prev_bars["Close"].iloc[-1])
                    gap_pct = round(((today_open - prev_day_close) / prev_day_close) * 100, 2)

            # Determine regime
            allow_longs = True
            reason = ""

            # Check Severe Gap-Down Breakout Risk
            if gap_pct <= -0.8 and latest_close < ema9:
                regime = "BEARISH (Gap Down)"
                allow_longs = False
                reason = f"Severe NIFTY opening gap-down ({gap_pct:+.2f}%) below EMA 9. Long entries vetoed."
            elif latest_close >= ema9 >= ema21:
                regime = "BULLISH"
                allow_longs = True
                reason = "NIFTY 50 in sustained uptrend (Close > EMA 9 > EMA 21)"
            elif latest_close <= ema9 <= ema21:
                regime = "BEARISH"
                allow_longs = False
                reason = "NIFTY 50 in intraday downtrend (Close < EMA 9 < EMA 21)"
            else:
                regime = "NEUTRAL"
                allow_longs = True
                reason = "NIFTY 50 in sideways consolidation / range"

            if event_info["is_elevated_vol"]:
                reason += f" | ⚡ {event_info['reason']}"

            if flows.get("bias") == "BEARISH":
                reason += f" | ⚠️ Institutional Selling Headwind (Net FII/DII: INR {flows.get('net_institutional_cr', 0):+,.0f} Cr)"

            return {
                "regime": regime,
                "price": round(latest_close, 2),
                "change_pct": change_pct,
                "gap_pct": gap_pct,
                "ema9": round(ema9, 2),
                "ema21": round(ema21, 2),
                "allow_longs": allow_longs,
                "vix": vix_val,
                "vix_high": vix_high,
                "vix_unknown": vix_unknown,
                "fii_dii_flows": flows,
                "event_multiplier": event_info["event_multiplier"],
                "reason": reason,
                "description": reason,
            }
        except Exception as e:
            # Strictly FAIL CLOSED if index regime cannot be verified
            reason_msg = f"Regime detection failed: {e}. Failing closed to protect capital."
            return {
                "regime": "UNKNOWN (FAIL-CLOSED)",
                "price": 0.0,
                "change_pct": 0.0,
                "gap_pct": 0.0,
                "allow_longs": False,
                "vix": vix_val,
                "vix_high": vix_high,
                "vix_unknown": True,
                "event_multiplier": 0.0,
                "reason": reason_msg,
                "description": reason_msg,
            }
