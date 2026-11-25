"""
One-time / on-demand repair script to remove incomplete daily bars (dated after the
last completed IST session) from cached *_1d.csv files in data/historical/.

Usage:
  python scripts/repair_partial_bars.py
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.common import data_loader  # noqa: E402


def repair_cache_dir(
    cache_dir: Path | None = None, now_ist: datetime | None = None
) -> list[tuple[str, int, str]]:
    """
    Strips any bars dated after the last completed IST session from every *_1d.csv file
    in cache_dir and writes repaired files atomically.
    Returns a list of (filename, rows_removed, last_removed_timestamp).
    """
    target_dir = cache_dir or data_loader.CACHE_DIR
    repaired: list[tuple[str, int, str]] = []
    if not target_dir.exists():
        return repaired

    for p in sorted(target_dir.glob("*_1d.csv")):
        df = pd.read_csv(p, index_col=0)
        if df.empty:
            continue
        idx = pd.to_datetime(df.index)
        df.index = (
            idx.tz_localize("Asia/Kolkata")
            if idx.tz is None
            else idx.tz_convert("Asia/Kolkata")
        )
        clean = data_loader._filter_completed_sessions(
            df, "1d", include_partial_today=False, now_ist=now_ist
        )
        if len(clean) < len(df):
            removed = len(df) - len(clean)
            last_ts = str(df.index[-1])
            data_loader._atomic_write_csv(clean, p)
            repaired.append((p.name, removed, last_ts))
    return repaired


def main() -> None:
    parser = argparse.ArgumentParser(description="Repair partial daily bars in cached CSVs.")
    parser.add_argument("--cache-dir", type=Path, default=None)
    args = parser.parse_args()

    cutoff = data_loader._last_completed_session_date()
    repaired = repair_cache_dir(cache_dir=args.cache_dir)
    print(f"Last completed IST session: {cutoff}")
    print(f"Repaired {len(repaired)} file(s), total rows removed: {sum(r[1] for r in repaired)}")
    for name, cnt, last_ts in repaired:
        print(f"  {name}: -{cnt} row(s) (removed {last_ts})")


if __name__ == "__main__":
    main()
