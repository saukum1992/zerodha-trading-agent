"""
Unit tests for scripts/trade.py eod summary (src/common/eod_summary.py).
"""

import json
import tempfile
from pathlib import Path

from src.common.eod_summary import generate_eod_summary
from tests._isolation import IsolatedTestCase


class TestEodSummary(IsolatedTestCase):
    def test_eod_summary_reads_logs_orders_positions_and_appends_file(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_dir = root / "logs"
            data_dir = root / "data"
            hist_dir = data_dir / "historical"
            log_dir.mkdir(parents=True)
            hist_dir.mkdir(parents=True)

            date_str = "2026-11-25"
            (log_dir / f"agent_{date_str}.log").write_text(
                "\n".join(
                    [
                        f"{date_str}T09:16:00+05:30 pid=100 mode=PAPER INFO HEARTBEAT | alive, last scan at 09:16, open positions 1",
                        f"{date_str}T09:17:00+05:30 pid=100 mode=PAPER INFO SCAN_START | strategy=STAGE2_BREAKOUT",
                        f"{date_str}T09:17:01+05:30 pid=100 mode=PAPER INFO REJECTION | symbol=INFY reason=rs_below_threshold",
                        f"{date_str}T09:17:02+05:30 pid=100 mode=PAPER INFO REJECTION | symbol=TCS reason=rs_below_threshold",
                        f"{date_str}T09:17:03+05:30 pid=100 mode=PAPER INFO REJECTION | symbol=SBIN reason=sector_cap",
                        f"{date_str}T15:26:00+05:30 pid=100 mode=PAPER INFO HEARTBEAT | alive, last scan at 15:25, open positions 1",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            (data_dir / "orders_paper.json").write_text(
                json.dumps(
                    [
                        {
                            "timestamp": f"{date_str}T09:30:00+05:30",
                            "symbol": "ONGC",
                            "transaction_type": "BUY",
                            "quantity": 10,
                            "price": 250.0,
                            "status": "COMPLETE",
                        }
                    ]
                ),
                encoding="utf-8",
            )
            (data_dir / "swing_portfolio_paper.json").write_text(
                json.dumps({"ONGC": {"quantity": 10, "entry_price": 250.0}}),
                encoding="utf-8",
            )
            (hist_dir / "ONGC_1y_1d.csv").write_text(
                "Datetime,Open,High,Low,Close,Volume\n"
                "2026-11-23 00:00:00+05:30,255,262,254,260.0,100000\n",
                encoding="utf-8",
            )

            out = generate_eod_summary(target_date=date_str, log_dir=log_dir, data_dir=data_dir)
            self.assertIn("Scan cycles: 1", out)
            self.assertIn("rs_below_threshold: 2", out)
            self.assertIn("full_session=True", out)
            self.assertIn("BUY 10x ONGC", out)
            self.assertIn("unrealized=Rs.+100.00", out)

            eod_file = log_dir / f"eod_{date_str}.txt"
            self.assertTrue(eod_file.exists())
            self.assertIn("EOD SUMMARY (2026-11-25)", eod_file.read_text(encoding="utf-8"))
