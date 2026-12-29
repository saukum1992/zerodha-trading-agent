"""Unit tests for shared daily position health review (src/swing/position_review.py)."""

import unittest

import tests._isolation  # noqa: F401
from src.swing.position_review import evaluate_daily_position_health


class TestDynamicPositionReview(unittest.TestCase):
    def test_grace_period_blocks_early_exit(self):
        res = evaluate_daily_position_health(
            entry_price=100.0,
            close_price=95.0,
            bars_held=2,
            target_1_hit=False,
            structure_ema=99.0,
            atr=2.0,
            adx=12.0,
            prev_weak_streak=5,
            grace_bars=3,
        )
        self.assertFalse(res.should_exit)
        self.assertEqual(res.weak_streak, 0)

    def test_target_1_hit_never_exits_via_dynamic_review(self):
        res = evaluate_daily_position_health(
            entry_price=100.0,
            close_price=90.0,
            bars_held=40,
            target_1_hit=True,
            structure_ema=105.0,
            atr=2.0,
            adx=10.0,
            prev_weak_streak=10,
        )
        self.assertFalse(res.should_exit)
        self.assertEqual(res.weak_streak, 0)

    def test_healthy_position_held_indefinitely_no_max_holding_days(self):
        # Held 60 trading sessions, grinding steadily above EMA-20 with strong ADX
        res = evaluate_daily_position_health(
            entry_price=100.0,
            close_price=107.0,
            bars_held=60,
            target_1_hit=False,
            structure_ema=105.0,
            atr=1.5,
            adx=28.0,
            prev_weak_streak=0,
        )
        self.assertFalse(res.should_exit)
        self.assertGreaterEqual(res.score, 70.0)
        self.assertEqual(res.weak_streak, 0)

    def test_weak_position_requires_confirmation_days(self):
        # Day 1 weak: streak becomes 1, no exit yet (confirm=2)
        day1 = evaluate_daily_position_health(
            entry_price=100.0,
            close_price=97.5,
            bars_held=5,
            target_1_hit=False,
            structure_ema=99.0,
            atr=2.0,
            adx=15.0,
            prev_weak_streak=0,
            exit_score_threshold=40.0,
            exit_confirm_days=2,
        )
        self.assertFalse(day1.should_exit)
        self.assertEqual(day1.weak_streak, 1)

        # Day 2 still weak: streak becomes 2 -> exit triggered
        day2 = evaluate_daily_position_health(
            entry_price=100.0,
            close_price=97.0,
            bars_held=6,
            target_1_hit=False,
            structure_ema=99.0,
            atr=2.0,
            adx=14.0,
            prev_weak_streak=day1.weak_streak,
            exit_score_threshold=40.0,
            exit_confirm_days=2,
        )
        self.assertTrue(day2.should_exit)
        self.assertEqual(day2.weak_streak, 2)
        self.assertIn("Dynamic Health Exit", day2.reason)

    def test_recovery_resets_weak_streak(self):
        res = evaluate_daily_position_health(
            entry_price=100.0,
            close_price=102.0,
            bars_held=6,
            target_1_hit=False,
            structure_ema=100.5,
            atr=2.0,
            adx=26.0,
            prev_weak_streak=1,
            exit_score_threshold=40.0,
            exit_confirm_days=2,
        )
        self.assertFalse(res.should_exit)
        self.assertEqual(res.weak_streak, 0)


if __name__ == "__main__":
    unittest.main()
