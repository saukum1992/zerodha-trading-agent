"""
Incremental candle fetch (src/common/data_loader.py).

The loader must return exactly what a full-window fetch would, while requesting only the new
tail when a trustworthy cache exists. Any doubt falls back to a full fetch:
corporate-action adjustment (overlap closes disagree), stale/short/corrupt cache, empty
response, fetch error.
"""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pandas as pd
import pytz

from src.common import data_loader
from tests._isolation import IsolatedTestCase

IST = pytz.timezone("Asia/Kolkata")
SYMBOL = "TESTSYM"


def _build_series(first_day: str, last_day: str, scale_before: tuple[str, float] | None = None):
    """15m bars 09:15..15:15 on weekdays between the two dates (inclusive)."""
    rows = []
    day = datetime.strptime(first_day, "%Y-%m-%d")
    end = datetime.strptime(last_day, "%Y-%m-%d")
    k = 0
    while day <= end:
        if day.weekday() < 5:
            for slot in range(25):
                ts = IST.localize(day.replace(hour=9, minute=15) + timedelta(minutes=15 * slot))
                base = 100.0 + 0.01 * k + (slot % 5) * 0.1
                f = 1.0
                if scale_before and day < datetime.strptime(scale_before[0], "%Y-%m-%d"):
                    f = scale_before[1]
                rows.append(
                    {
                        "date": ts,
                        "open": base * f,
                        "high": (base + 0.5) * f,
                        "low": (base - 0.5) * f,
                        "close": (base + 0.2) * f,
                        "volume": 1000 + k,
                    }
                )
                k += 1
        day += timedelta(days=1)
    return rows


class FakeKite:
    """Serves ``rows`` filtered by request range and by what 'exists' yet (available_until)."""

    def __init__(self, rows, available_until=None):
        self.rows = rows
        self.available_until = available_until
        self.calls: list[tuple[str, str]] = []
        self.fail_on_call: set[int] = set()
        self.empty_on_call: set[int] = set()

    def historical_data(self, instrument_token, from_date, to_date, interval):
        n = len(self.calls)
        self.calls.append((from_date, to_date))
        if n in self.fail_on_call:
            raise RuntimeError("boom")
        if n in self.empty_on_call:
            return []
        lo = IST.localize(datetime.strptime(from_date, "%Y-%m-%d"))
        hi = IST.localize(datetime.strptime(to_date, "%Y-%m-%d %H:%M:%S"))
        out = []
        for r in self.rows:
            if self.available_until is not None and r["date"] > self.available_until:
                continue
            if lo <= r["date"] <= hi:
                out.append(dict(r))
        return out


def _now(y, m, d, h=16, mi=0):
    return IST.localize(datetime(y, m, d, h, mi))


class _Base(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        for target, value in [
            (data_loader.config, ("DATA_SOURCE", "zerodha")),
            (data_loader.config, ("INCREMENTAL_FETCH_ENABLED", True)),
        ]:
            p = patch.object(target, value[0], value[1])
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(data_loader, "get_instrument_token_map", return_value={SYMBOL: 12345})
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(data_loader, "_throttle_kite_request", lambda *a, **k: None)
        p.start()
        self.addCleanup(p.stop)

    def _load(self, kite, now, period="5d", interval="15m"):
        mock_dt = MagicMock(wraps=datetime)
        mock_dt.now.return_value = now
        with (
            patch("src.common.data_loader.datetime", mock_dt),
            patch.object(data_loader, "_get_kite", return_value=kite),
        ):
            return data_loader.get_historical_candles(SYMBOL, period=period, interval=interval)

    def _cache_path(self, period="5d", interval="15m"):
        return data_loader.CACHE_DIR / f"{SYMBOL}_{period}_{interval}.csv"


class TestIncrementalFetch(_Base):
    def test_second_cycle_requests_only_the_tail_and_matches_full_fetch(self):
        rows = _build_series("2026-11-16", "2026-11-27")
        kite = FakeKite(rows, available_until=IST.localize(datetime(2026, 11, 26, 15, 15)))
        first = self._load(kite, _now(2026, 11, 26))
        self.assertEqual(len(kite.calls), 1)
        full_from = kite.calls[0][0]

        kite.available_until = None  # Friday's bars now exist
        kite.calls.clear()
        second = self._load(kite, _now(2026, 11, 27))
        self.assertEqual(len(kite.calls), 1, "incremental fetch must be a single request")
        self.assertGreater(kite.calls[0][0], full_from, "tail request must start later")

        # Reference: what a full-window fetch returns, with no cache at all.
        self._cache_path().unlink()
        ref_kite = FakeKite(rows)
        reference = self._load(ref_kite, _now(2026, 11, 27))
        pd.testing.assert_frame_equal(second, reference, check_dtype=False)
        self.assertGreater(len(second), len(first) - 25)
        self.assertFalse(second.index.duplicated().any())
        self.assertTrue(second.index.is_monotonic_increasing)

    def test_forming_last_bar_is_overwritten_by_final_values(self):
        rows = _build_series("2026-11-16", "2026-11-27")
        kite = FakeKite(rows, available_until=IST.localize(datetime(2026, 11, 26, 15, 15)))
        self._load(kite, _now(2026, 11, 26))
        # Corrupt only the last cached bar, as if it had been captured mid-formation.
        cached = data_loader._read_cached_candles(self._cache_path())
        cached.iloc[-1, cached.columns.get_loc("Close")] = 1.23
        data_loader._atomic_write_csv(cached, self._cache_path())

        kite.available_until = None
        out = self._load(kite, _now(2026, 11, 27))
        truth = {r["date"]: r["close"] for r in rows}
        last_cached_ts = cached.index[-1]
        self.assertAlmostEqual(float(out.loc[last_cached_ts, "Close"]), truth[last_cached_ts])

    def test_cache_file_holds_merged_window(self):
        rows = _build_series("2026-11-16", "2026-11-27")
        kite = FakeKite(rows, available_until=IST.localize(datetime(2026, 11, 26, 15, 15)))
        self._load(kite, _now(2026, 11, 26))
        kite.available_until = None
        out = self._load(kite, _now(2026, 11, 27))
        on_disk = data_loader._read_cached_candles(self._cache_path())
        pd.testing.assert_frame_equal(on_disk, out, check_dtype=False, check_freq=False)

    def test_old_bars_outside_window_are_trimmed(self):
        rows = _build_series("2026-11-09", "2026-11-27")
        kite = FakeKite(rows, available_until=IST.localize(datetime(2026, 11, 26, 15, 15)))
        self._load(kite, _now(2026, 11, 26))
        kite.available_until = None
        out = self._load(kite, _now(2026, 11, 27))
        window_start = pd.Timestamp("2026-11-20").tz_localize("Asia/Kolkata")  # now - (5d + 2)
        self.assertTrue((out.index >= window_start).all())
        self.assertEqual(out.index[0].date().isoformat(), "2026-11-20")


class TestIncrementalFallbacks(_Base):
    def _prime(self, rows):
        kite = FakeKite(rows, available_until=IST.localize(datetime(2026, 11, 26, 15, 15)))
        self._load(kite, _now(2026, 11, 26))
        kite.available_until = None
        kite.calls.clear()
        return kite

    def _reference(self, rows, now):
        self._cache_path().unlink(missing_ok=True)
        return self._load(FakeKite(rows), now)

    def test_corporate_action_adjustment_forces_full_refetch(self):
        rows = _build_series("2026-11-16", "2026-11-27")
        kite = self._prime(rows)
        # Broker now serves split-adjusted history: every bar before 2026-11-27 is halved.
        kite.rows = _build_series("2026-11-16", "2026-11-27", scale_before=("2026-11-27", 0.5))
        out = self._load(kite, _now(2026, 11, 27))
        self.assertEqual(len(kite.calls), 2, "incremental attempt then full refetch")
        self.assertNotEqual(kite.calls[0][0], kite.calls[1][0])
        expected = self._reference(kite.rows, _now(2026, 11, 27))
        pd.testing.assert_frame_equal(out, expected, check_dtype=False)
        # No unadjusted pre-split bars may survive from the old cache.
        self.assertLess(float(out["Close"].iloc[0]), 60.0)

    def test_corrupt_cache_forces_full_fetch(self):
        rows = _build_series("2026-11-16", "2026-11-27")
        kite = self._prime(rows)
        self._cache_path().write_text("not,a,csv\n\x00\x01garbage")
        out = self._load(kite, _now(2026, 11, 27))
        self.assertEqual(len(kite.calls), 1)
        pd.testing.assert_frame_equal(
            out, self._reference(rows, _now(2026, 11, 27)), check_dtype=False
        )

    def test_cache_older_than_window_forces_full_fetch(self):
        rows = _build_series("2026-11-02", "2026-12-04")
        kite = self._prime(rows)
        out = self._load(kite, _now(2026, 12, 4))  # cache ends 11-26, window starts 11-27
        self.assertEqual(len(kite.calls), 1)
        self.assertEqual(kite.calls[0][0], "2026-11-27")
        self.assertEqual(out.index[0].date().isoformat(), "2026-11-27")

    def test_cache_not_reaching_window_start_forces_full_fetch(self):
        rows = _build_series("2026-11-16", "2026-11-27")
        kite = self._prime(rows)
        cached = data_loader._read_cached_candles(self._cache_path())
        data_loader._atomic_write_csv(cached[cached.index >= "2026-11-26"], self._cache_path())
        self._load(kite, _now(2026, 11, 27))
        self.assertEqual(len(kite.calls), 1)
        self.assertEqual(kite.calls[0][0], "2026-11-20")

    def test_incremental_fetch_error_falls_back_to_full(self):
        rows = _build_series("2026-11-16", "2026-11-27")
        kite = self._prime(rows)
        kite.fail_on_call = {0}
        out = self._load(kite, _now(2026, 11, 27))
        self.assertEqual(len(kite.calls), 2)
        pd.testing.assert_frame_equal(
            out, self._reference(rows, _now(2026, 11, 27)), check_dtype=False
        )

    def test_empty_incremental_response_falls_back_to_full(self):
        rows = _build_series("2026-11-16", "2026-11-27")
        kite = self._prime(rows)
        kite.empty_on_call = {0}
        out = self._load(kite, _now(2026, 11, 27))
        self.assertEqual(len(kite.calls), 2)
        self.assertGreater(len(out), 50)

    def test_disabled_flag_always_does_full_fetch(self):
        rows = _build_series("2026-11-16", "2026-11-27")
        kite = self._prime(rows)
        with patch.object(data_loader.config, "INCREMENTAL_FETCH_ENABLED", False):
            self._load(kite, _now(2026, 11, 27))
        self.assertEqual(len(kite.calls), 1)
        self.assertEqual(kite.calls[0][0], "2026-11-20")

    def test_no_cache_does_one_full_fetch(self):
        rows = _build_series("2026-11-16", "2026-11-27")
        kite = FakeKite(rows)
        self._load(kite, _now(2026, 11, 27))
        self.assertEqual(len(kite.calls), 1)
        self.assertEqual(kite.calls[0][0], "2026-11-20")


class TestMergeHelpers(IsolatedTestCase):
    def _frame(self, closes, start="2026-11-23 09:15"):
        idx = pd.date_range(start, periods=len(closes), freq="15min", tz="Asia/Kolkata")
        return pd.DataFrame(
            {
                "Open": closes,
                "High": [c + 1 for c in closes],
                "Low": [c - 1 for c in closes],
                "Close": closes,
                "Volume": [100] * len(closes),
            },
            index=idx,
        )

    def test_merge_requires_enough_overlap(self):
        cached = self._frame([100, 101, 102, 103])
        fresh = self._frame([103, 104], start="2026-11-23 10:00")  # only the cache's last bar
        self.assertIsNone(data_loader._merge_incremental(cached, fresh, datetime(2026, 11, 20)))

    def test_merge_rejects_close_mismatch(self):
        cached = self._frame([100, 101, 102, 103, 104])
        fresh = self._frame([50.5, 51, 51.5, 52], start="2026-11-23 09:30")
        self.assertIsNone(data_loader._merge_incremental(cached, fresh, datetime(2026, 11, 20)))

    def test_merge_accepts_tiny_float_noise(self):
        cached = self._frame([100.0, 101.0, 102.0, 103.0, 104.0])
        fresh = self._frame([101.00001, 102.0, 103.0, 104.0, 105.0], start="2026-11-23 09:30")
        merged = data_loader._merge_incremental(cached, fresh, datetime(2026, 11, 20))
        self.assertIsNotNone(merged)
        assert merged is not None
        self.assertEqual(len(merged), 6)

    def test_empty_fresh_returns_none(self):
        cached = self._frame([1, 2, 3, 4])
        self.assertIsNone(
            data_loader._merge_incremental(cached, cached.iloc[0:0], datetime(2026, 1, 1))
        )

    def test_fetch_start_none_for_tiny_cache(self):
        self.assertIsNone(
            data_loader._incremental_fetch_start(self._frame([1, 2]), datetime(2026, 11, 20), "15m")
        )


class TestKiteCliPath(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        for target, name, value in [
            (data_loader.config, "DATA_SOURCE", "kite_cli"),
            (data_loader.config, "INCREMENTAL_FETCH_ENABLED", True),
        ]:
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(data_loader, "get_instrument_token_map", return_value={SYMBOL: 12345})
        p.start()
        self.addCleanup(p.stop)

    def _cli_rows(self, rows, lo, hi, until=None):
        out = []
        for r in rows:
            if until is not None and r["date"] > until:
                continue
            if lo <= r["date"] <= hi:
                out.append(
                    [r["date"].isoformat(), r["open"], r["high"], r["low"], r["close"], r["volume"]]
                )
        return out

    def test_kite_cli_second_cycle_is_incremental(self):
        rows = _build_series("2026-11-16", "2026-11-27")
        calls = []
        state = {"until": IST.localize(datetime(2026, 11, 26, 15, 15))}

        def fake_fetch(instrument_token, interval, from_dt, to_dt, **kw):
            calls.append(from_dt)
            return self._cli_rows(
                rows, IST.localize(from_dt), IST.localize(to_dt), until=state["until"]
            )

        def run(now):
            mock_dt = MagicMock(wraps=datetime)
            mock_dt.now.return_value = now
            with (
                patch("src.common.data_loader.datetime", mock_dt),
                patch.object(data_loader, "fetch_kite_cli_candles", side_effect=fake_fetch),
            ):
                return data_loader.get_historical_candles(SYMBOL, period="5d", interval="15m")

        run(_now(2026, 11, 26))
        state["until"] = None
        calls.clear()
        out = run(_now(2026, 11, 27))
        self.assertEqual(len(calls), 1)
        self.assertGreater(calls[0], datetime(2026, 11, 20))

        cache = data_loader.CACHE_DIR / f"{SYMBOL}_5d_15m.csv"
        cache.unlink()
        calls.clear()
        reference = run(_now(2026, 11, 27))
        pd.testing.assert_frame_equal(out, reference, check_dtype=False)


class TestFreshDailyCacheReuse(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        for target, name, value in [
            (data_loader.config, "DATA_SOURCE", "kite_cli"),
            (data_loader.config, "REUSE_FRESH_DAILY_CACHE", True),
        ]:
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(data_loader, "get_instrument_token_map", return_value={SYMBOL: 12345})
        p.start()
        self.addCleanup(p.stop)

    def _daily_rows(self, start: str, end: str):
        days = pd.bdate_range(start, end, tz="Asia/Kolkata")
        return [[d.isoformat(), 100.0, 102.0, 99.0, 101.0, 10000] for d in days]

    def _run_daily(self, now, rows, calls):
        def fake_fetch(instrument_token, interval, from_dt, to_dt, **kw):
            calls.append((from_dt, to_dt))
            lo = pd.Timestamp(from_dt).tz_localize("Asia/Kolkata")
            hi = pd.Timestamp(to_dt).tz_localize("Asia/Kolkata")
            return [r for r in rows if lo <= pd.Timestamp(r[0]) <= hi]

        mock_dt = MagicMock(wraps=datetime)
        mock_dt.now.return_value = now
        with (
            patch("src.common.data_loader.datetime", mock_dt),
            patch.object(data_loader, "fetch_kite_cli_candles", side_effect=fake_fetch),
        ):
            return data_loader.get_historical_candles(SYMBOL, period="1mo", interval="1d")

    def test_fresh_daily_cache_skips_remote_fetch_during_market_hours(self):
        rows = self._daily_rows("2026-10-01", "2026-11-26")
        calls = []
        # Warm cache on 2026-11-27 09:20 IST (last completed session is 2026-11-26).
        first = self._run_daily(_now(2026, 11, 27, 9, 20), rows, calls)
        self.assertEqual(len(calls), 1)
        calls.clear()
        # Next cycle at 13:30 IST reuses cache without calling kite-cli at all.
        second = self._run_daily(_now(2026, 11, 27, 13, 30), rows, calls)
        self.assertEqual(len(calls), 0)
        pd.testing.assert_frame_equal(second, first, check_dtype=False, check_freq=False)

    def test_daily_cache_refetches_after_session_close(self):
        rows = self._daily_rows("2026-10-01", "2026-11-26")
        calls = []
        self._run_daily(_now(2026, 11, 27, 13, 30), rows, calls)
        calls.clear()
        # After 15:30 IST on 2026-11-27, cache ending 2026-11-26 is stale and must refetch.
        rows_with_today = self._daily_rows("2026-10-01", "2026-11-27")
        self._run_daily(_now(2026, 11, 27, 15, 45), rows_with_today, calls)
        self.assertGreaterEqual(len(calls), 1)

    def test_disabled_flag_forces_daily_fetch(self):
        rows = self._daily_rows("2026-10-01", "2026-11-26")
        calls = []
        self._run_daily(_now(2026, 11, 27, 9, 20), rows, calls)
        calls.clear()
        with patch.object(data_loader.config, "REUSE_FRESH_DAILY_CACHE", False):
            self._run_daily(_now(2026, 11, 27, 13, 30), rows, calls)
        self.assertGreaterEqual(len(calls), 1)


if __name__ == "__main__":
    import unittest

    unittest.main()
