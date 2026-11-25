"""
Data validation script for cached historical NSE daily CSVs in data/historical/.
Checks:
  1. Duplicate dates
  2. NaN values in OHLCV
  3. OHLC consistency (High >= max(O, C), Low <= min(O, C), High >= Low, Close > 0)
  4. Single-day moves > 25%
  5. Symbols with < 600 bars (3y_1d)
  6. Byte-identical files across symbols
"""

import hashlib
import sys
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_HIST_DIR = PROJECT_ROOT / "data" / "historical"


def validate_historical_data(hist_dir: Path = DATA_HIST_DIR) -> dict[str, list[str]]:
    issues: dict[str, list[str]] = {
        "duplicate_dates": [],
        "nan_values": [],
        "ohlc_inconsistent": [],
        "single_day_move_gt_25pct": [],
        "short_history_lt_600": [],
        "identical_files": [],
    }

    csv_files = sorted(hist_dir.glob("*_3y_1d.csv"))
    hashes: dict[str, list[str]] = {}

    for csv_path in csv_files:
        sym = csv_path.name.replace("_3y_1d.csv", "")
        raw = csv_path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        hashes.setdefault(digest, []).append(sym)

        df = pd.read_csv(csv_path)
        if df.empty:
            issues["short_history_lt_600"].append(f"{sym}: 0 bars")
            continue

        # 1. Duplicate dates
        date_col = "Datetime" if "Datetime" in df.columns else df.columns[0]
        dups = int(df[date_col].duplicated().sum())
        if dups > 0:
            issues["duplicate_dates"].append(f"{sym}: {dups} duplicate date(s)")

        # 2. NaNs
        ohlcv = [c for c in ["Open", "High", "Low", "Close", "Volume"] if c in df.columns]
        nan_cnt = int(df[ohlcv].isna().sum().sum())
        if nan_cnt > 0:
            issues["nan_values"].append(f"{sym}: {nan_cnt} NaN(s)")

        # 3. OHLC consistency
        bad_ohlc = df[
            (df["High"] < df[["Open", "Close"]].max(axis=1))
            | (df["Low"] > df[["Open", "Close"]].min(axis=1))
            | (df["High"] < df["Low"])
            | (df["Close"] <= 0)
        ]
        if not bad_ohlc.empty:
            issues["ohlc_inconsistent"].append(f"{sym}: {len(bad_ohlc)} inconsistent bar(s)")

        # 4. Single-day moves > 25%
        pct = df["Close"].pct_change().abs()
        jumps = df[pct > 0.25]
        for idx, row in jumps.iterrows():
            mv = float(pct.loc[idx]) * 100
            issues["single_day_move_gt_25pct"].append(
                f"{sym} ({str(row[date_col])[:10]}): {mv:.1f}%"
            )

        # 5. Fewer than 600 bars
        if len(df) < 600:
            first_dt = str(df.iloc[0][date_col])[:10]
            issues["short_history_lt_600"].append(
                f"{sym}: {len(df)} bars (starts {first_dt})"
            )

    # 6. Identical files
    for digest, syms in hashes.items():
        if len(syms) > 1:
            issues["identical_files"].append(f"{' == '.join(syms)} (sha256={digest[:12]})")

    return issues


def main() -> int:
    print(f"Validating 3y daily CSVs in {DATA_HIST_DIR} ...")
    issues = validate_historical_data()
    for category, items in issues.items():
        print(f"\n[{category}] ({len(items)}):")
        if not items:
            print("  OK (none)")
        else:
            for item in items:
                print(f"  - {item}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
