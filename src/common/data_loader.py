import json
import os
import tempfile
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytz
import yfinance as yf

from src.common import config
from src.common.atomic_io import atomic_write_json
from src.common.auth import get_active_kite_client, get_kite_client
from src.common.events import MARKET_CLOSE, is_exchange_holiday
from src.common.kite_cli_client import (
    fetch_historical_candles as fetch_kite_cli_candles,
)

IST = pytz.timezone("Asia/Kolkata")

_kite_rate_limiter_lock = threading.Lock()
_last_kite_request_time = 0.0


def _throttle_kite_request(min_interval: float = 0.35):
    """
    Enforces maximum <= 3 requests per second to strictly comply with Zerodha Kite API rate limits.
    Prevents HTTP 429 Too Many Requests errors across parallel worker threads.
    """
    global _last_kite_request_time
    with _kite_rate_limiter_lock:
        now = time.time()
        elapsed = now - _last_kite_request_time
        if elapsed < min_interval:
            time.sleep(min_interval - elapsed)
        _last_kite_request_time = time.time()


DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
CACHE_DIR = DATA_DIR / "historical"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
INSTRUMENTS_CACHE_FILE = DATA_DIR / "instruments_cache.json"


def _is_trading_day(target_date: date) -> bool:
    """Returns True if target_date is a weekday and not an exchange holiday."""
    if target_date.weekday() >= 5:
        return False
    is_hol, _ = is_exchange_holiday(target_date)
    return not is_hol


def _last_completed_session_date(now_ist: datetime | None = None) -> date:
    """
    Returns the date of the most recently completed NSE daily session in IST.
    Today's daily bar is treated as complete only strictly after 15:30 IST on a trading day.
    """
    now = now_ist
    if now is None:
        now = datetime.now(IST)
    elif now.tzinfo is None:
        now = IST.localize(now)
    else:
        now = now.astimezone(IST)

    today = now.date()
    if _is_trading_day(today) and now.time() > MARKET_CLOSE:
        return today

    candidate = today - timedelta(days=1)
    for _ in range(30):
        if _is_trading_day(candidate):
            return candidate
        candidate -= timedelta(days=1)
    return candidate


def _filter_completed_sessions(
    df: pd.DataFrame,
    interval: str,
    include_partial_today: bool = False,
    now_ist: datetime | None = None,
) -> pd.DataFrame:
    """Drops incomplete daily/weekly bars dated after the last completed IST session."""
    if df is None or df.empty or include_partial_today:
        return df
    iv = interval.lower()
    if "d" not in iv and "w" not in iv:
        return df

    cutoff = _last_completed_session_date(now_ist)
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is not None:
        bar_dates = idx.tz_convert("Asia/Kolkata").date
    else:
        bar_dates = idx.date
    return df.loc[bar_dates <= cutoff].copy()


def _atomic_write_csv(df: pd.DataFrame, target_path: Path) -> None:
    """Atomically writes a DataFrame to CSV via a temporary file in the same directory."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target_path.stem}_", suffix=".tmp", dir=str(target_path.parent)
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        df.to_csv(tmp_path)
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


# Incremental candle fetch -------------------------------------------------------------
# Re-downloading the whole lookback window for every symbol on every cycle is wasteful:
# only the newest bars change. When a usable on-disk cache exists we fetch just the tail
# (with an overlap), verify the overlap agrees with the cache, and merge. Any doubt
# (corporate-action adjustment, corrupt/short cache, empty response, fetch error) falls
# back to the full fetch, so the result is always what a full fetch would have returned.
# Controlled via config.toml ([trading].incremental_fetch_enabled -> config.INCREMENTAL_FETCH_ENABLED).
_INCREMENTAL_OVERLAP_DAYS_INTRADAY = 2
_INCREMENTAL_OVERLAP_DAYS_DAILY = 10
_OVERLAP_CLOSE_TOLERANCE = 1e-3  # 0.1% relative; splits/bonuses shift closes by far more
_MIN_OVERLAP_BARS = 2
# Longest realistic run of non-trading days (weekend + exchange holidays) at a window edge.
_CACHE_WINDOW_START_SLACK_DAYS = 5
_OHLCV = ["Open", "High", "Low", "Close", "Volume"]


def _normalize_candle_index(df: pd.DataFrame) -> pd.DataFrame:
    """Returns df with a tz-aware Asia/Kolkata DatetimeIndex."""
    out = df.copy()
    dt_index = pd.to_datetime(out.index)
    if dt_index.tz is None:
        out.index = dt_index.tz_localize("Asia/Kolkata")
    else:
        out.index = dt_index.tz_convert("Asia/Kolkata")
    return out


def _read_cached_candles(path: Path) -> pd.DataFrame:
    """Reads a candle cache CSV into a clean tz-aware OHLCV frame. Raises on any problem."""
    df = _normalize_candle_index(pd.read_csv(path, index_col=0))
    return df[_OHLCV].dropna()


def _incremental_fetch_start(
    cached: pd.DataFrame, window_start_dt: datetime, interval: str
) -> datetime | None:
    """
    Returns the (naive IST) start date for an incremental fetch, or ``None`` when the cache
    cannot be trusted as a base and a full fetch is required.
    """
    if cached is None or len(cached) < _MIN_OVERLAP_BARS + 1:
        return None
    window_start = pd.Timestamp(window_start_dt).tz_localize("Asia/Kolkata")
    first, last = cached.index[0], cached.index[-1]
    if last < window_start:
        return None  # cache entirely older than the requested window
    if first > window_start + pd.Timedelta(days=_CACHE_WINDOW_START_SLACK_DAYS):
        return None  # cache does not reach back far enough to cover the window
    iv = interval.lower()
    is_daily_or_longer = "d" in iv or "w" in iv
    overlap = (
        _INCREMENTAL_OVERLAP_DAYS_DAILY
        if is_daily_or_longer
        else _INCREMENTAL_OVERLAP_DAYS_INTRADAY
    )
    start = last.tz_convert("Asia/Kolkata").tz_localize(None).normalize() - timedelta(days=overlap)
    return max(start.to_pydatetime(), pd.Timestamp(window_start_dt).to_pydatetime())


def _merge_incremental(
    cached: pd.DataFrame, fresh: pd.DataFrame, window_start_dt: datetime
) -> pd.DataFrame | None:
    """
    Merges a freshly fetched tail into the cache. Returns ``None`` (=> do a full fetch) if the
    overlapping closed bars disagree with the cache, which signals a corporate-action
    adjustment or a bad cache. The cache's last bar is excluded from the comparison because
    it may have been a still-forming intraday bar when it was written.
    """
    if fresh is None or fresh.empty:
        return None
    comparable_idx = cached.index[:-1].intersection(fresh.index)
    if len(comparable_idx) < _MIN_OVERLAP_BARS:
        return None
    old_close = cached.loc[comparable_idx, "Close"].astype(float)
    new_close = fresh.loc[comparable_idx, "Close"].astype(float)
    rel_diff = ((old_close - new_close).abs() / new_close.abs().where(new_close != 0)).max()
    if not pd.notna(rel_diff) or rel_diff > _OVERLAP_CLOSE_TOLERANCE:
        return None

    merged = pd.concat([cached[~cached.index.isin(fresh.index)], fresh]).sort_index()
    window_start = pd.Timestamp(window_start_dt).tz_localize("Asia/Kolkata")
    merged = merged[merged.index >= window_start]
    merged = merged[~merged.index.duplicated(keep="last")]
    return merged.astype(fresh[_OHLCV].dtypes.to_dict())[_OHLCV]


def _load_fresh_daily_cache(
    cache_file: Path,
    from_dt: datetime,
    interval: str,
    *,
    include_partial_today: bool,
    now_ist: datetime,
    date_granularity: bool,
) -> pd.DataFrame | None:
    """
    Returns cached completed daily (``1d``) bars when the local CSV already covers the
    requested window through the most recently completed NSE session.

    Avoids re-fetching 99 unchanged daily histories on every swing poll cycle while still
    falling through to incremental/full fetches whenever the session rolls over, the cache
    is missing/short/corrupt, or ``config.REUSE_FRESH_DAILY_CACHE`` is disabled.
    """
    if not getattr(config, "REUSE_FRESH_DAILY_CACHE", True) or include_partial_today:
        return None
    iv = interval.lower()
    if "d" not in iv or "w" in iv or not cache_file.exists():
        return None
    try:
        cached = _read_cached_candles(cache_file)
        if len(cached) < 5:
            return None
        window_start_naive = (
            pd.Timestamp(from_dt.date()).to_pydatetime() if date_granularity else from_dt
        )
        window_start = pd.Timestamp(window_start_naive).tz_localize("Asia/Kolkata")
        first = cached.index[0]
        if first > window_start + pd.Timedelta(days=_CACHE_WINDOW_START_SLACK_DAYS):
            return None
        cutoff = _last_completed_session_date(now_ist)
        last_bar_date = pd.Timestamp(cached.index[-1]).tz_convert("Asia/Kolkata").date()
        if last_bar_date < cutoff:
            return None
        filtered = _filter_completed_sessions(
            cached, interval, include_partial_today=False, now_ist=now_ist
        )
        filtered = filtered[filtered.index >= window_start]
        if len(filtered) < 5 or filtered[["Open", "High", "Low", "Close"]].isna().any().any():
            return None
        return filtered
    except Exception:
        return None


def _fetch_candles_incremental(
    fetch_fn,
    cache_file: Path,
    from_dt: datetime,
    to_dt: datetime,
    interval: str,
    *,
    date_granularity: bool,
) -> pd.DataFrame:
    """
    Returns the full-window candle frame, fetching only the new tail when a trustworthy
    cache exists. ``fetch_fn(from_dt, to_dt)`` must return a normalized tz-aware OHLCV frame.

    ``date_granularity`` states how the source interprets ``from_dt``: Kite Connect takes a
    date only (the window opens at that day's midnight); kite-cli takes the exact timestamp.
    The merged window must open at the same instant a full fetch would.
    """
    window_start = pd.Timestamp(from_dt.date()).to_pydatetime() if date_granularity else from_dt
    if config.INCREMENTAL_FETCH_ENABLED and cache_file.exists():
        try:
            cached = _read_cached_candles(cache_file)
            start = _incremental_fetch_start(cached, window_start, interval)
            if start is not None:
                fresh = fetch_fn(start, to_dt)
                merged = _merge_incremental(cached, fresh, window_start)
                if merged is not None:
                    return merged
        except Exception:
            pass  # any doubt -> full fetch below
    return fetch_fn(from_dt, to_dt)


SYMBOL_ALIASES = {
    "TATAMOTORS": "TMPV",  # Tata Motors demerged into TMPV (Passenger/EV) and TMCV (Commercial)
    "TATAMOTOR": "TMPV",
    "HFCL": "HFCL-BE",  # HFCL is currently traded under NSE Trade-for-Trade (BE) surveillance series
    "^NSEI": "NIFTY 50",
    "NIFTY": "NIFTY 50",
    "^INDIAVIX": "INDIA VIX",
    "INDIAVIX": "INDIA VIX",
}

INTERVAL_MAP_ZERODHA = {
    "1m": "minute",
    "3m": "3minute",
    "5m": "5minute",
    "10m": "10minute",
    "15m": "15minute",
    "30m": "30minute",
    "60m": "60minute",
    "1h": "60minute",
    "1d": "day",
    "d": "day",
}

_token_map_memory: dict[str, int] | None = None
_kite_client = None


def _get_kite():
    global _kite_client
    _kite_client = get_kite_client()
    return _kite_client


def get_instrument_token_map() -> dict[str, int]:
    """
    Returns symbol -> instrument_token mapping from Zerodha NSE master list.
    Caches to data/instruments_cache.json to avoid querying on every restart.
    """
    global _token_map_memory
    if _token_map_memory is not None:
        return _token_map_memory

    # Check disk cache validity (refreshed daily)
    if INSTRUMENTS_CACHE_FILE.exists():
        try:
            mtime = datetime.fromtimestamp(os.path.getmtime(INSTRUMENTS_CACHE_FILE)).date()
            if mtime == date.today():
                with open(INSTRUMENTS_CACHE_FILE) as f:
                    cached_data = json.load(f)
                    if isinstance(cached_data, dict):
                        _token_map_memory = cached_data
                        return _token_map_memory
        except Exception:
            pass

    # Download from Zerodha Kite using non-interactive session only so early
    # restarts (e.g. 06:54 IST before 08:00 reminder) never send unscheduled login prompts.
    try:
        kite = get_active_kite_client()
        if kite is None:
            raise RuntimeError("No active Kite session yet; reusing cached instruments_cache.json")
        instruments = kite.instruments("NSE")
        token_map = {item["tradingsymbol"]: item["instrument_token"] for item in instruments}
        # Also map base symbols for surveillance/trade-for-trade series (e.g., -BE, -BZ, -SM)
        for sym, tok in list(token_map.items()):
            if "-" in sym:
                base = sym.split("-")[0]
                if base not in token_map:
                    token_map[base] = tok

        # Add index tokens & aliases
        token_map["NIFTY 50"] = 256265
        token_map["^NSEI"] = 256265
        token_map["NIFTY"] = 256265
        token_map["INDIA VIX"] = 264969
        token_map["^INDIAVIX"] = 264969
        token_map["INDIAVIX"] = 264969
        token_map["TATAMOTORS"] = token_map.get("TMPV", 884737)
        for alias, target in SYMBOL_ALIASES.items():
            if target in token_map and alias not in token_map:
                token_map[alias] = token_map[target]

        INSTRUMENTS_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(INSTRUMENTS_CACHE_FILE, token_map, indent=None)

        _token_map_memory = token_map
        return _token_map_memory
    except Exception as e:
        print(f"[Warning] Could not fetch Zerodha instruments list: {e}")
        if INSTRUMENTS_CACHE_FILE.exists():
            try:
                with open(INSTRUMENTS_CACHE_FILE) as f:
                    cached_data = json.load(f)
                    if isinstance(cached_data, dict):
                        _token_map_memory = cached_data
                        return _token_map_memory
            except Exception:
                pass
        return {}


def _get_zerodha_historical_candles(
    symbol: str, period: str, interval: str, include_partial_today: bool = False
) -> pd.DataFrame:
    """
    Fetches real-time exchange candles directly from Zerodha Kite Connect Historical Data API.
    """
    clean_sym = symbol.upper().strip()
    lookup_sym = SYMBOL_ALIASES.get(clean_sym, clean_sym)

    token_map = get_instrument_token_map()
    token = token_map.get(lookup_sym) or token_map.get(clean_sym)
    if not token and "-" not in clean_sym:
        # Check Trade-for-Trade / Surveillance series suffixes
        for suffix in ("-BE", "-BZ", "-SM"):
            cand_sym = f"{clean_sym}{suffix}"
            if cand_sym in token_map:
                token = token_map[cand_sym]
                lookup_sym = cand_sym
                break

    if not token:
        raise ValueError(
            f"No Zerodha instrument token found for '{symbol}' (looked up '{lookup_sym}')"
        )

    kite_interval = INTERVAL_MAP_ZERODHA.get(interval.lower(), "15minute")

    # Map period string to lookback days
    period_days = 30
    p = period.lower().strip()
    if p.endswith("d"):
        period_days = max(1, int(p[:-1])) + 2
    elif p.endswith("mo"):
        period_days = max(1, int(p[:-2])) * 30 + 5
    elif p.endswith("y"):
        period_days = max(1, int(p[:-1])) * 365 + 10

    refresh_now_ist = datetime.now(IST)
    to_dt = refresh_now_ist.replace(tzinfo=None)
    from_dt = to_dt - timedelta(days=period_days)

    safe_symbol = clean_sym.replace("&", "_AND_").replace("^", "").replace(" ", "_")
    cache_file = CACHE_DIR / f"{safe_symbol}_{period}_{interval}.csv"
    fresh_daily = _load_fresh_daily_cache(
        cache_file,
        from_dt,
        interval,
        include_partial_today=include_partial_today,
        now_ist=refresh_now_ist,
        date_granularity=True,
    )
    if fresh_daily is not None:
        return fresh_daily

    kite = None

    try:
        kite = _get_kite()

        def _fetch_zerodha(f_dt: datetime, t_dt: datetime) -> pd.DataFrame:
            # Rate throttle to respect Zerodha Kite limit (<= 3 requests / second)
            _throttle_kite_request()
            # Pass exact timestamp to to_date so Kite returns up to the current minute rather than midnight
            raw_data = kite.historical_data(
                instrument_token=token,
                from_date=f_dt.strftime("%Y-%m-%d"),
                to_date=t_dt.strftime("%Y-%m-%d %H:%M:%S"),
                interval=kite_interval,
            )
            if not raw_data:
                raise ValueError(
                    f"Zerodha returned empty candle array for {symbol} (token {token})"
                )
            frame = (
                pd.DataFrame(raw_data)
                .rename(
                    columns={
                        "date": "Datetime",
                        "open": "Open",
                        "high": "High",
                        "low": "Low",
                        "close": "Close",
                        "volume": "Volume",
                    }
                )
                .set_index("Datetime")
            )
            frame = _normalize_candle_index(frame)
            return frame[_OHLCV].dropna()

        df = _fetch_candles_incremental(
            _fetch_zerodha, cache_file, from_dt, to_dt, interval, date_granularity=True
        )

        if df.empty or len(df) < 5:
            raise ValueError(f"Insufficient candle history returned for {symbol} ({len(df)} bars)")

        completed_df = _filter_completed_sessions(
            df, interval, include_partial_today=False, now_ist=refresh_now_ist
        )
        _atomic_write_csv(completed_df, cache_file)
        if not include_partial_today:
            df = completed_df
    except Exception as fetch_err:
        try:
            if kite and hasattr(kite, "reqsession") and kite.reqsession:
                kite.reqsession.close()
        except Exception:
            pass
        fallback_file = cache_file if cache_file.exists() else None
        if not fallback_file:
            candidates = list(CACHE_DIR.glob(f"{safe_symbol}_*_{interval}.csv"))
            if candidates:
                fallback_file = candidates[0]
        if fallback_file and fallback_file.exists():
            from src.common.agent_logger import log_event

            log_event(
                f"DATA_ERROR | symbol={symbol} detail=api_fetch_failed_using_cache:{fetch_err}",
                level=30,
            )
            print(
                f"[DataLoader] Using cached historical candles for {symbol} ({fallback_file.name})"
            )
            df = _read_cached_candles(fallback_file)
            completed_df = _filter_completed_sessions(
                df, interval, include_partial_today=False, now_ist=refresh_now_ist
            )
            if len(completed_df) < len(df):
                _atomic_write_csv(completed_df, fallback_file)
            if not include_partial_today:
                df = completed_df
            if df.empty or len(df) < 5:
                raise fetch_err
        else:
            raise fetch_err

    # Data Integrity Checks:
    # 1. Zero-volume check on latest completed bar (Equities only; indices report 0 volume)
    is_index = any(
        idx_name in clean_sym for idx_name in ("NIFTY", "VIX", "SENSEX", "BANKNIFTY", "^")
    )
    if not is_index and df["Volume"].iloc[-1] <= 0 and df["Volume"].iloc[-2] <= 0:
        raise ValueError(
            f"Zero traded volume detected across recent candles for equity {symbol} (Illiquid feed)"
        )

    # 2. Check for NaN or inf values in OHLC
    if df[["Open", "High", "Low", "Close"]].isna().any().any():
        raise ValueError(f"Corrupt candle data containing NaN values detected for {symbol}")

    # 3. Candle Freshness Check:
    # During live market hours (9:15 - 15:30 IST, Mon-Fri), ensure latest completed bar is fresh for intraday feeds
    is_weekday = refresh_now_ist.weekday() < 5
    market_start = refresh_now_ist.replace(hour=9, minute=15, second=0, microsecond=0)
    market_end = refresh_now_ist.replace(hour=15, minute=30, second=0, microsecond=0)
    is_intraday = "d" not in interval.lower() and "w" not in interval.lower()
    if is_intraday and is_weekday and (market_start <= refresh_now_ist <= market_end):
        last_candle_time = pd.Timestamp(df.index[-1]).to_pydatetime()
        elapsed_mins = (refresh_now_ist - last_candle_time).total_seconds() / 60.0
        max_allowed_delay = 35.0 if "15" in interval else 15.0
        if elapsed_mins > max_allowed_delay:
            raise ValueError(
                f"Stale candle data detected for {symbol}: latest candle is from "
                f"{last_candle_time.strftime('%H:%M')} IST ({elapsed_mins:.0f}m old). Feed delayed."
            )

    # The completed-session cache was already written atomically right after the fetch.
    return df


def _get_yfinance_candles(
    symbol: str, period: str, interval: str, include_partial_today: bool = False
) -> pd.DataFrame:
    """
    Fetches historical OHLCV data using Yahoo Finance (free fallback).
    """
    clean_symbol = symbol.upper().strip()
    if clean_symbol in SYMBOL_ALIASES:
        clean_symbol = SYMBOL_ALIASES[clean_symbol]

    if (
        not clean_symbol.endswith(".NS")
        and not clean_symbol.endswith(".BO")
        and not clean_symbol.startswith("^")
    ):
        ticker_symbol = f"{clean_symbol}.NS"
    else:
        ticker_symbol = clean_symbol

    yf_symbol = ticker_symbol.replace("&", "%26")
    safe_file_symbol = ticker_symbol.replace("&", "_AND_").replace("^", "").replace("%", "")
    cache_file = CACHE_DIR / f"{safe_file_symbol}_{period}_{interval}.csv"

    refresh_now_ist = datetime.now(IST)
    ticker = yf.Ticker(yf_symbol)
    df = ticker.history(period=period, interval=interval)

    if df.empty:
        raise ValueError(f"No historical data returned from yfinance for: {ticker_symbol}")

    df = df[["Open", "High", "Low", "Close", "Volume"]].copy()
    df.dropna(inplace=True)
    df.index = pd.to_datetime(df.index)
    if df.index.tz is None:
        df.index = df.index.tz_localize("Asia/Kolkata")
    else:
        df.index = df.index.tz_convert("Asia/Kolkata")
    completed_df = _filter_completed_sessions(
        df, interval, include_partial_today=False, now_ist=refresh_now_ist
    )
    _atomic_write_csv(completed_df, cache_file)
    return df if include_partial_today else completed_df


def check_unexplained_corporate_action_gap(
    df: pd.DataFrame, max_gap_pct: float = 0.10
) -> tuple[bool, str]:
    """
    Detects artificial price gaps caused by unadjusted stock splits, bonus issues,
    or corporate actions in historical candles that distort ATR, SuperTrend, and indicators.
    """
    if df is None or len(df) < 5 or "Close" not in df.columns or "Open" not in df.columns:
        return False, "Insufficient data"

    closes = df["Close"].values
    opens = df["Open"].values
    for i in range(1, len(df)):
        if closes[i - 1] <= 0:
            continue
        gap = abs(opens[i] - closes[i - 1]) / closes[i - 1]
        if gap >= max_gap_pct:
            return (
                True,
                f"Unadjusted corporate action gap detected ({gap * 100:.1f}% jump between bars)",
            )
    return False, "No artificial gaps"


def _get_kite_cli_candles(
    symbol: str, period: str, interval: str, include_partial_today: bool = False
) -> pd.DataFrame:
    """
    Fetches exchange candles via ``kite-cli`` (``zerodha/kite-cli``) using a numeric
    instrument token resolved from ``data/instruments_cache.json`` so the CLI does
    not need to download/parse its ~90 MB instrument master on memory-constrained VMs.
    """
    clean_sym = symbol.upper().strip()
    lookup_sym = SYMBOL_ALIASES.get(clean_sym, clean_sym)

    token_map = get_instrument_token_map()
    token = token_map.get(lookup_sym) or token_map.get(clean_sym)
    if not token and "-" not in clean_sym:
        for suffix in ("-BE", "-BZ", "-SM"):
            cand_sym = f"{clean_sym}{suffix}"
            if cand_sym in token_map:
                token = token_map[cand_sym]
                lookup_sym = cand_sym
                break

    if not token:
        raise ValueError(
            f"No Zerodha instrument token found for '{symbol}' (looked up '{lookup_sym}')"
        )

    period_days = 30
    p = period.lower().strip()
    if p.endswith("d"):
        period_days = max(1, int(p[:-1])) + 2
    elif p.endswith("mo"):
        period_days = max(1, int(p[:-2])) * 30 + 5
    elif p.endswith("y"):
        period_days = max(1, int(p[:-1])) * 365 + 10

    refresh_now_ist = datetime.now(IST)
    to_dt = refresh_now_ist.replace(tzinfo=None)
    from_dt = to_dt - timedelta(days=period_days)

    safe_symbol = clean_sym.replace("&", "_AND_").replace("^", "").replace(" ", "_")
    cache_file = CACHE_DIR / f"{safe_symbol}_{period}_{interval}.csv"
    fresh_daily = _load_fresh_daily_cache(
        cache_file,
        from_dt,
        interval,
        include_partial_today=include_partial_today,
        now_ist=refresh_now_ist,
        date_granularity=False,
    )
    if fresh_daily is not None:
        return fresh_daily

    def _fetch_kite_cli(f_dt: datetime, t_dt: datetime) -> pd.DataFrame:
        raw_rows = fetch_kite_cli_candles(
            instrument_token=int(token),
            interval=interval,
            from_dt=f_dt,
            to_dt=t_dt,
        )
        if not raw_rows:
            raise ValueError(f"kite-cli returned empty candle array for {symbol} (token {token})")
        trimmed = [row[:6] for row in raw_rows if isinstance(row, list) and len(row) >= 6]
        frame = pd.DataFrame(trimmed, columns=["Datetime", *_OHLCV]).set_index("Datetime")
        return _normalize_candle_index(frame)[_OHLCV].dropna().copy()

    df = _fetch_candles_incremental(
        _fetch_kite_cli, cache_file, from_dt, to_dt, interval, date_granularity=False
    )

    if df.empty or len(df) < 5:
        raise ValueError(f"Insufficient kite-cli candle history for {symbol} ({len(df)} bars)")

    completed_df = _filter_completed_sessions(
        df, interval, include_partial_today=False, now_ist=refresh_now_ist
    )
    _atomic_write_csv(completed_df, cache_file)
    return df if include_partial_today else completed_df


def get_historical_candles(
    symbol: str, period: str = "1mo", interval: str = "15m", include_partial_today: bool = False
) -> pd.DataFrame:
    """
    Universal Historical Candle Loader.
    - ``zerodha`` : Direct Zerodha Kite Connect Historical Data API (paid add-on).
    - ``kite_cli``: Official ``zerodha/kite-cli`` subprocess using ``--instrument-token``
                    (free personal session, no paid historical API required).
    - ``yfinance``: Public Yahoo Finance API fallback.
    Fails loudly with detailed error context instead of silently swapping feeds.
    """
    data_src = getattr(config, "DATA_SOURCE", "zerodha").lower()
    if data_src == "zerodha":
        # Fail loudly so execution is never silently degraded with delayed public data
        return _get_zerodha_historical_candles(
            symbol, period=period, interval=interval, include_partial_today=include_partial_today
        )
    if data_src == "kite_cli":
        return _get_kite_cli_candles(
            symbol, period=period, interval=interval, include_partial_today=include_partial_today
        )
    return _get_yfinance_candles(
        symbol, period=period, interval=interval, include_partial_today=include_partial_today
    )
