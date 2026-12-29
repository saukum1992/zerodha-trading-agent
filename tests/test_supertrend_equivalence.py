"""
SuperTrend array-recursion equivalence.

``_supertrend_trend`` replaced a ``Series.iloc[i] = ...`` loop. The perf commit proved
bit-identical output against a frozen copy of that implementation (see git history). The
follow-up fix intentionally changed behavior, so here the optimized array recursion is
checked against an independent index-by-index textbook reference on NaN-free bands.
"""

import unittest

import numpy as np
import pandas as pd

import tests._isolation  # noqa: F401  (activates data/ isolation even when run alone)
from src.intraday.strategies import SuperTrendStrategy, _supertrend_trend


def _reference_recursion(close, basic_ub, basic_lb):
    """Index-by-index textbook SuperTrend (Pine-style) used as an independent reference."""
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
            trend[i] = -1 if close[i] < final_lb[i] else 1
        else:
            trend[i] = 1 if close[i] > final_ub[i] else -1
        st[i] = final_lb[i] if trend[i] == 1 else final_ub[i]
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
    def test_recursion_matches_reference_with_valid_bands_and_flips(self):
        """NaN-free bands drive every flip branch; the arrays must match exactly."""
        flips_seen = 0
        for seed in range(25):
            df = _make_ohlc(500, seed, drift=0.0)
            close = df["Close"].to_numpy()
            atr = (df["High"] - df["Low"]).rolling(10, min_periods=1).mean().to_numpy()
            hl2 = ((df["High"] + df["Low"]) / 2).to_numpy()
            ub, lb = hl2 + 2.0 * atr, hl2 - 2.0 * atr
            t_new, st_new = _supertrend_trend(close, ub.copy(), lb.copy())
            t_old, st_old = _reference_recursion(close, ub.copy(), lb.copy())
            np.testing.assert_array_equal(t_new, t_old)
            np.testing.assert_array_equal(st_new[1:], st_old[1:])  # st[0] is a placeholder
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
