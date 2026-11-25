"""
Unit tests for scripts/repair_partial_bars.py using temporary files.
"""

import tempfile
from datetime import datetime
from pathlib import Path

import pandas as pd
import pytz

from scripts.repair_partial_bars import repair_cache_dir
from tests._isolation import IsolatedTestCase

IST = pytz.timezone("Asia/Kolkata")


class TestRepairPartialBars(IsolatedTestCase):
    def _write_sample_csv(self, path: Path, dates: list[str]) -> None:
        idx = [IST.localize(datetime.strptime(d, "%Y-%m-%d")) for d in dates]
        df = pd.DataFrame(
            {
                "Open": [100.0 + i for i in range(len(dates))],
                "High": [105.0 + i for i in range(len(dates))],
                "Low": [95.0 + i for i in range(len(dates))],
                "Close": [102.0 + i for i in range(len(dates))],
                "Volume": [10000 + i for i in range(len(dates))],
            },
            index=idx,
        )
        df.index.name = "Datetime"
        df.to_csv(path)

    def test_repair_removes_partial_today_before_1530_ist(self):
        with tempfile.TemporaryDirectory() as td:
            cache_dir = Path(td)
            polluted = cache_dir / "ABB_1y_1d.csv"
            clean = cache_dir / "INFY_1y_1d.csv"
            self._write_sample_csv(polluted, ["2026-11-20", "2026-11-23", "2026-11-25"])
            self._write_sample_csv(clean, ["2026-11-20", "2026-11-23"])

            now_10am = IST.localize(datetime(2026, 11, 25, 10, 21, 0))
            repaired = repair_cache_dir(cache_dir=cache_dir, now_ist=now_10am)

            self.assertEqual(len(repaired), 1)
            self.assertEqual(repaired[0][0], "ABB_1y_1d.csv")
            self.assertEqual(repaired[0][1], 1)

            df_abb = pd.read_csv(polluted, index_col=0)
            self.assertEqual(len(df_abb), 2)
            self.assertNotIn("2026-11-25", "".join(df_abb.index.astype(str)))

    def test_repair_keeps_today_after_1530_ist(self):
        with tempfile.TemporaryDirectory() as td:
            cache_dir = Path(td)
            f = cache_dir / "ABB_3y_1d.csv"
            self._write_sample_csv(f, ["2026-11-20", "2026-11-23", "2026-11-25"])

            now_4pm = IST.localize(datetime(2026, 11, 25, 16, 0, 0))
            repaired = repair_cache_dir(cache_dir=cache_dir, now_ist=now_4pm)
            self.assertEqual(repaired, [])
            self.assertEqual(len(pd.read_csv(f, index_col=0)), 3)
