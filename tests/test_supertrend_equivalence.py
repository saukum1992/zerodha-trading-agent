"""
SuperTrend array-recursion equivalence.

``_supertrend_trend`` replaced a ``Series.iloc[i] = ...`` loop. These tests keep a frozen
copy of that original implementation (``_legacy_generate_signals``) and assert the new code
produces identical output, including on NaN-seeded inputs and on NaN-free bands that
exercise every trend-flip branch.
"""

import unittest

import numpy as np
import pandas as pd

import tests._isolation  # noqa: F401  (activates data/ isolation even when run alone)
from src.intraday.strategies import SuperTrendStrategy, _supertrend_trend


def _legacy_generate_signals(df: pd.DataFrame, period: int, multiplier: float) -> pd.DataFrame:
    """Frozen copy of the original pandas-indexed SuperTrend implementation."""
    data = df.copy()
    hl = data["High"] - data["Low"]
    hc = (data["High"] - data["Close"].shift(1)).abs()
    lc = (data["Low"] - data["Close"].shift(1)).abs()
    tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
    atr = tr.rolling(window=period).mean()
    hl2 = (data["High"] + data["Low"]) / 2
    basic_ub = hl2 + (multiplier * atr)
    basic_lb = hl2 - (multiplier * atr)

    final_ub = basic_ub.copy()
    final_lb = basic_lb.copy()
    supertrend = pd.Series(0.0, index=data.index)
    trend = pd.Series(1, index=data.index)

    for i in range(1, len(data)):
        if (
            basic_ub.iloc[i] < final_ub.iloc[i - 1]
            or data["Close"].iloc[i - 1] > final_ub.iloc[i - 1]
        ):
            final_ub.iloc[i] = basic_ub.iloc[i]
        else:
            final_ub.iloc[i] = final_ub.iloc[i - 1]

        if (
            basic_lb.iloc[i] > final_lb.iloc[i - 1]
            or data["Close"].iloc[i - 1] < final_lb.iloc[i - 1]
        ):
            final_lb.iloc[i] = basic_lb.iloc[i]
        else:
            final_lb.iloc[i] = final_lb.iloc[i - 1]

        if trend.iloc[i - 1] == 1:
            if data["Close"].iloc[i] < final_ub.iloc[i]:
                trend.iloc[i] = -1
                supertrend.iloc[i] = final_ub.iloc[i]
            else:
                trend.iloc[i] = 1
                supertrend.iloc[i] = final_lb.iloc[i]
        else:
            if data["Close"].iloc[i] > final_lb.iloc[i]:
                trend.iloc[i] = 1
                supertrend.iloc[i] = final_lb.iloc[i]
            else:
                trend.iloc[i] = -1
                supertrend.iloc[i] = final_ub.iloc[i]

    data["supertrend"] = supertrend
    data["signal"] = trend
    data["position"] = data["signal"].diff()
    return data


def _legacy_recursion(close, basic_ub, basic_lb):
    """Legacy recursion over arrays, written with the original index-by-index logic."""
    n = len(close)
    final_ub = basic_ub.copy()
    final_lb = basic_lb.copy()
    st = np.zeros(n)
    trend = np.ones(n, dtype=np.int64)
    for i in range(1, n):
        if basic_ub[i] < final_ub[i - 1] or close[i - 1] > final_ub[i - 1]:
            final_ub[i] = basic_ub[i]
        else:
            final_ub[i] = final_ub[i - 1]
        if basic_lb[i] > final_lb[i - 1] or close[i - 1] < final_lb[i - 1]:
            final_lb[i] = basic_lb[i]
        else:
            final_lb[i] = final_lb[i - 1]
        if trend[i - 1] == 1:
            if close[i] < final_ub[i]:
                trend[i], st[i] = -1, final_ub[i]
            else:
                trend[i], st[i] = 1, final_lb[i]
        else:
            if close[i] > final_lb[i]:
                trend[i], st[i] = 1, final_lb[i]
            else:
                trend[i], st[i] = -1, final_ub[i]
    return trend, st


def _make_ohlc(n: int, seed: int, drift: float = 0.0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 + np.cumsum(rng.normal(drift, 1.0, n))
    idx = pd.date_range("2026-01-01 09:15", periods=n, freq="15min", tz="Asia/Kolkata")
    return pd.DataFrame(
        {
            "Open": close,
            "High": close + rng.uniform(0, 1.5, n),
            "Low": close - rng.uniform(0, 1.5, n),
            "Close": close + rng.normal(0, 0.3, n),
            "Volume": rng.integers(1_000, 50_000, n),
        },
        index=idx,
    )


class TestSuperTrendEquivalence(unittest.TestCase):
    def test_generate_signals_matches_legacy(self):
        for seed in range(6):
            for period, mult in [(10, 3.0), (7, 2.0), (14, 1.5), (3, 0.5)]:
                for n in (0, 1, 2, 5, 11, 60, 400):
                    df = _make_ohlc(n, seed, drift=(-0.1, 0.0, 0.1)[seed % 3])
                    new = SuperTrendStrategy(period, mult).generate_signals(df)
                    old = _legacy_generate_signals(df, period, mult)
                    pd.testing.assert_frame_equal(new, old, check_exact=True)

    def test_recursion_matches_legacy_with_valid_bands_and_flips(self):
        """NaN-free bands drive every flip branch; the arrays must match exactly."""
        flips_seen = 0
        for seed in range(25):
            df = _make_ohlc(500, seed, drift=0.0)
            close = df["Close"].to_numpy()
            atr = (df["High"] - df["Low"]).rolling(10, min_periods=1).mean().to_numpy()
            hl2 = ((df["High"] + df["Low"]) / 2).to_numpy()
            ub, lb = hl2 + 2.0 * atr, hl2 - 2.0 * atr
            t_new, st_new = _supertrend_trend(close, ub.copy(), lb.copy())
            t_old, st_old = _legacy_recursion(close, ub.copy(), lb.copy())
            np.testing.assert_array_equal(t_new, t_old)
            np.testing.assert_array_equal(st_new, st_old)
            flips_seen += int((np.diff(t_new) != 0).sum())
        self.assertGreater(flips_seen, 50, "test data must actually exercise trend flips")

    def test_dtypes_preserved(self):
        out = SuperTrendStrategy().generate_signals(_make_ohlc(50, 0))
        self.assertEqual(out["signal"].dtype, np.int64)
        self.assertEqual(out["supertrend"].dtype, np.float64)

    def test_input_frame_not_mutated(self):
        df = _make_ohlc(50, 0)
        before = df.copy()
        SuperTrendStrategy().generate_signals(df)
        pd.testing.assert_frame_equal(df, before)


if __name__ == "__main__":
    unittest.main()
