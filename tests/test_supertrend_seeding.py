"""
SuperTrend must seed its bands once the ATR window is full.

Regression: the bands were seeded from NaN ATR values, every comparison against NaN was
False, so the final bands stayed NaN forever and ``signal`` was permanently +1. That made the
SuperTrend voter in ``EnsembleMultiStrategy`` an unconditional BUY vote that could never vote
SELL.
"""

import unittest

import numpy as np
import pandas as pd

import tests._isolation  # noqa: F401  (activates data/ isolation even when run alone)
from src.intraday.strategies import EnsembleMultiStrategy, SuperTrendStrategy, _supertrend_trend


def _frame(close: np.ndarray, spread: float = 0.5) -> pd.DataFrame:
    idx = pd.date_range("2026-01-01 09:15", periods=len(close), freq="15min", tz="Asia/Kolkata")
    return pd.DataFrame(
        {
            "Open": close,
            "High": close + spread,
            "Low": close - spread,
            "Close": close,
            "Volume": 10_000,
        },
        index=idx,
    )


def _up_crash_up() -> np.ndarray:
    return np.concatenate(
        [
            np.linspace(100, 130, 60),  # steady uptrend
            np.linspace(130, 80, 60),  # sharp sell-off
            np.linspace(80, 120, 60),  # recovery
        ]
    )


class TestSuperTrendSeeding(unittest.TestCase):
    def test_falling_market_turns_bearish(self):
        out = SuperTrendStrategy(10, 3.0).generate_signals(_frame(np.linspace(130, 80, 120)))
        self.assertEqual(int(out["signal"].iloc[-1]), -1)

    def test_rising_market_stays_bullish_after_warmup(self):
        out = SuperTrendStrategy(10, 3.0).generate_signals(_frame(np.linspace(80, 130, 120)))
        self.assertTrue((out["signal"].iloc[10:] == 1).all())

    def test_trend_flips_both_ways(self):
        out = SuperTrendStrategy(10, 3.0).generate_signals(_frame(_up_crash_up()))
        sig = out["signal"].iloc[10:].tolist()
        self.assertIn(-1, sig)
        self.assertEqual(sig[0], 1)
        self.assertEqual(sig[-1], 1)
        first_bear = sig.index(-1)
        self.assertIn(1, sig[first_bear:])

    def test_supertrend_line_finite_after_warmup_and_tracks_trend(self):
        period = 10
        out = SuperTrendStrategy(period, 3.0).generate_signals(_frame(_up_crash_up()))
        post = out.iloc[period - 1 :]
        self.assertFalse(post["supertrend"].isna().any())
        bull = post[post["signal"] == 1]
        bear = post[post["signal"] == -1]
        # Support sits below price in an uptrend; resistance sits above price in a downtrend.
        self.assertTrue((bull["supertrend"] <= bull["Close"] + 1e-9).all())
        self.assertTrue((bear["supertrend"] >= bear["Close"] - 1e-9).all())

    def test_warmup_bars_have_no_opinion(self):
        period = 10
        out = SuperTrendStrategy(period, 3.0).generate_signals(_frame(np.linspace(100, 120, 50)))
        self.assertTrue((out["signal"].iloc[: period - 1] == 0).all())
        self.assertTrue(out["supertrend"].iloc[: period - 1].isna().all())
        self.assertNotEqual(int(out["signal"].iloc[period - 1]), 0)

    def test_series_shorter_than_atr_window_is_all_neutral(self):
        out = SuperTrendStrategy(10, 3.0).generate_signals(_frame(np.linspace(100, 110, 6)))
        self.assertTrue((out["signal"] == 0).all())

    def test_empty_and_single_bar_do_not_crash(self):
        for n in (0, 1):
            out = SuperTrendStrategy().generate_signals(_frame(np.linspace(100, 101, n)))
            self.assertEqual(len(out), n)

    def test_nan_close_bar_is_never_the_seed(self):
        close = np.linspace(100, 120, 40)
        close[9] = np.nan
        trend, st = _supertrend_trend(
            close,
            np.where(np.arange(40) >= 9, close + 5, np.nan),
            np.where(np.arange(40) >= 9, close - 5, np.nan),
        )
        self.assertEqual(int(trend[9]), 0)
        self.assertTrue(np.isnan(st[9]))


class TestEnsembleUsesLiveSuperTrend(unittest.TestCase):
    def test_supertrend_can_now_cast_sell_votes(self):
        out = EnsembleMultiStrategy().generate_signals(_frame(np.linspace(130, 80, 150)))
        self.assertEqual(int(out["sig_supertrend"].iloc[-1]), -1)
        self.assertGreaterEqual(int(out["sell_votes"].iloc[-1]), 1)

    def test_supertrend_no_longer_forces_a_buy_vote_in_a_downtrend(self):
        out = EnsembleMultiStrategy().generate_signals(_frame(np.linspace(130, 80, 150)))
        # Previously sig_supertrend was +1 on every bar, so one more agreeing voter was
        # enough to emit BUY even deep in a downtrend.
        self.assertFalse((out["sig_supertrend"] == 1).all())
        self.assertNotEqual(int(out["signal"].iloc[-1]), 1)


if __name__ == "__main__":
    unittest.main()
