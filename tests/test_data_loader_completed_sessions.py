"""
Tests for completed-session filtering, atomic cache writes, and polluted-cache repair
in src/common/data_loader.py.
"""

from datetime import datetime
from unittest.mock import MagicMock, patch

import pandas as pd
import pytz

from src.common import data_loader
from tests._isolation import IsolatedTestCase

IST = pytz.timezone("Asia/Kolkata")


def _make_kite_rows(dates: list[str], last_close: float = 6887.0, last_vol: int = 23246) -> list[dict]:
    rows = []
    for i, d in enumerate(dates):
        is_last = i == len(dates) - 1
        rows.append(
            {
                "date": IST.localize(datetime.strptime(d, "%Y-%m-%d")),
                "open": 6900.0,
                "high": 6930.0,
                "low": 6850.0,
                "close": last_close if is_last else 6868.5 + i,
                "volume": last_vol if is_last else 133000 + i * 100,
            }
        )
    return rows


class TestDataLoaderCompletedSessions(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        p = patch.object(data_loader.config, "DATA_SOURCE", "zerodha")
        p.start()
        self.addCleanup(p.stop)

    def _mock_datetime(self, fixed_ist: datetime):
        mock_dt = MagicMock(wraps=datetime)
        mock_dt.now.return_value = fixed_ist
        return patch("src.common.data_loader.datetime", mock_dt)

    def test_10am_ist_excludes_partial_today_from_return_and_cache(self):
        fixed_now = IST.localize(datetime(2026, 11, 25, 10, 0, 0))
        dates = [
            "2026-11-17",
            "2026-11-18",
            "2026-11-19",
            "2026-11-20",
            "2026-11-23",
            "2026-11-25",
        ]
        mock_kite = MagicMock()
        mock_kite.historical_data.return_value = _make_kite_rows(dates)

        with (
            self._mock_datetime(fixed_now),
            patch("src.common.data_loader.get_instrument_token_map", return_value={"ABB": 13}),
            patch("src.common.data_loader._get_kite", return_value=mock_kite),
            patch("src.common.data_loader._throttle_kite_request"),
        ):
            df = data_loader.get_historical_candles("ABB", period="1y", interval="1d")

        last_date = pd.DatetimeIndex(df.index).tz_convert("Asia/Kolkata").date[-1]
        self.assertEqual(str(last_date), "2026-11-23")
        self.assertEqual(len(df), 5)

        cache_file = data_loader.CACHE_DIR / "ABB_1y_1d.csv"
        self.assertTrue(cache_file.exists())
        cached = pd.read_csv(cache_file, index_col=0)
        cached_dates = pd.to_datetime(cached.index).tz_convert("Asia/Kolkata").date
        self.assertNotIn(datetime(2026, 11, 25).date(), list(cached_dates))

    def test_16pm_ist_includes_completed_today(self):
        fixed_now = IST.localize(datetime(2026, 11, 25, 16, 0, 0))
        dates = [
            "2026-11-17",
            "2026-11-18",
            "2026-11-19",
            "2026-11-20",
            "2026-11-23",
            "2026-11-25",
        ]
        mock_kite = MagicMock()
        mock_kite.historical_data.return_value = _make_kite_rows(dates, last_close=6910.0, last_vol=135000)

        with (
            self._mock_datetime(fixed_now),
            patch("src.common.data_loader.get_instrument_token_map", return_value={"ABB": 13}),
            patch("src.common.data_loader._get_kite", return_value=mock_kite),
            patch("src.common.data_loader._throttle_kite_request"),
        ):
            df = data_loader.get_historical_candles("ABB", period="1y", interval="1d")

        last_date = pd.DatetimeIndex(df.index).tz_convert("Asia/Kolkata").date[-1]
        self.assertEqual(str(last_date), "2026-11-25")
        self.assertEqual(len(df), 6)

        cache_file = data_loader.CACHE_DIR / "ABB_1y_1d.csv"
        cached = pd.read_csv(cache_file, index_col=0)
        self.assertEqual(len(cached), 6)

    def test_weekend_and_known_nse_holiday_do_not_break(self):
        # Known NSE holiday: 2026-11-24 (Guru Nanak Jayanti in EXCHANGE_HOLIDAYS_NSE_BSE)
        holiday_now = IST.localize(datetime(2026, 11, 24, 16, 0, 0))
        self.assertEqual(
            data_loader._last_completed_session_date(holiday_now),
            datetime(2026, 11, 23).date(),
        )

        # Weekend: Saturday 2026-11-28
        weekend_now = IST.localize(datetime(2026, 11, 28, 12, 0, 0))
        self.assertEqual(
            data_loader._last_completed_session_date(weekend_now),
            datetime(2026, 11, 27).date(),
        )

        dates = ["2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20", "2026-11-23"]
        mock_kite = MagicMock()
        mock_kite.historical_data.return_value = _make_kite_rows(dates)
        with (
            self._mock_datetime(holiday_now),
            patch("src.common.data_loader.get_instrument_token_map", return_value={"ABB": 13}),
            patch("src.common.data_loader._get_kite", return_value=mock_kite),
            patch("src.common.data_loader._throttle_kite_request"),
        ):
            df = data_loader.get_historical_candles("ABB", period="1y", interval="1d")
        self.assertEqual(len(df), 5)

    def test_polluted_cache_is_repaired_on_read(self):
        fixed_now = IST.localize(datetime(2026, 11, 25, 10, 5, 0))
        cache_file = data_loader.CACHE_DIR / "ABB_3y_1d.csv"
        dates = [
            "2026-11-17",
            "2026-11-18",
            "2026-11-19",
            "2026-11-20",
            "2026-11-23",
            "2026-11-25",
        ]
        polluted_df = pd.DataFrame(_make_kite_rows(dates)).rename(
            columns={
                "date": "Datetime",
                "open": "Open",
                "high": "High",
                "low": "Low",
                "close": "Close",
                "volume": "Volume",
            }
        ).set_index("Datetime")
        polluted_df.to_csv(cache_file)

        mock_kite = MagicMock()
        mock_kite.historical_data.side_effect = RuntimeError("Offline")

        with (
            self._mock_datetime(fixed_now),
            patch("src.common.data_loader.get_instrument_token_map", return_value={"ABB": 13}),
            patch("src.common.data_loader._get_kite", return_value=mock_kite),
            patch("src.common.data_loader._throttle_kite_request"),
        ):
            df = data_loader.get_historical_candles("ABB", period="3y", interval="1d")

        last_date = pd.DatetimeIndex(df.index).tz_convert("Asia/Kolkata").date[-1]
        self.assertEqual(str(last_date), "2026-11-23")

        repaired = pd.read_csv(cache_file, index_col=0)
        repaired_dates = pd.to_datetime(repaired.index).tz_convert("Asia/Kolkata").date
        self.assertNotIn(datetime(2026, 11, 25).date(), list(repaired_dates))

    def test_1y_and_3y_agree_on_shared_dates_after_intraday_refresh(self):
        dates = [
            "2026-11-17",
            "2026-11-18",
            "2026-11-19",
            "2026-11-20",
            "2026-11-23",
            "2026-11-25",
        ]
        mock_kite_1y = MagicMock()
        mock_kite_1y.historical_data.return_value = _make_kite_rows(dates, last_close=6887.0, last_vol=23246)
        mock_kite_3y = MagicMock()
        mock_kite_3y.historical_data.return_value = _make_kite_rows(dates, last_close=6919.5, last_vol=42726)

        with (
            self._mock_datetime(IST.localize(datetime(2026, 11, 25, 10, 0, 0))),
            patch("src.common.data_loader.get_instrument_token_map", return_value={"ABB": 13}),
            patch("src.common.data_loader._get_kite", return_value=mock_kite_1y),
            patch("src.common.data_loader._throttle_kite_request"),
        ):
            df_1y = data_loader.get_historical_candles("ABB", period="1y", interval="1d")

        with (
            self._mock_datetime(IST.localize(datetime(2026, 11, 25, 14, 0, 0))),
            patch("src.common.data_loader.get_instrument_token_map", return_value={"ABB": 13}),
            patch("src.common.data_loader._get_kite", return_value=mock_kite_3y),
            patch("src.common.data_loader._throttle_kite_request"),
        ):
            df_3y = data_loader.get_historical_candles("ABB", period="3y", interval="1d")

        shared = df_1y.index.intersection(df_3y.index)
        self.assertEqual(len(shared), 5)
        pd.testing.assert_frame_equal(df_1y.loc[shared], df_3y.loc[shared])
