"""
Cycle scheduling: fixed-rate cadence + bar-close wake-up (src/common/scheduling.py).

Invariants:
  * The next cycle is never later than ``cycle_start + poll_interval`` (monitoring frequency is
    never reduced; stops / kill-switch cadence is preserved).
  * A cycle runs shortly after each bar close when that is earlier than the regular tick.
  * An overrunning cycle is followed by a short idle gap, not a back-to-back cycle.
"""

import random
import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytz

import tests._isolation  # noqa: F401  (activates data/ isolation even when run alone)
from src.common import scheduling
from src.common.scheduling import (
    bar_minutes_from_interval,
    next_bar_close_wakeup,
    seconds_until_next_cycle,
    wait_slices,
)

IST = pytz.timezone("Asia/Kolkata")


def at(h, m, s=0):
    return IST.localize(datetime(2026, 11, 25, h, m, s))


class TestBarMinutes(unittest.TestCase):
    def test_parses_minute_intervals(self):
        self.assertEqual(bar_minutes_from_interval("15m"), 15)
        self.assertEqual(bar_minutes_from_interval("5m"), 5)
        self.assertEqual(bar_minutes_from_interval(" 30M "), 30)
        self.assertEqual(bar_minutes_from_interval("60m"), 60)
        self.assertEqual(bar_minutes_from_interval("1h"), 60)

    def test_daily_and_unparseable_have_no_bar(self):
        for v in ("1d", "d", "1w", "", None, "abc", "0m"):
            self.assertIsNone(bar_minutes_from_interval(v), v)


class TestNextBarCloseWakeup(unittest.TestCase):
    def test_mid_bar_wakes_after_next_boundary_plus_buffer(self):
        self.assertEqual(next_bar_close_wakeup(at(9, 20), 15), at(9, 30, 5))
        self.assertEqual(next_bar_close_wakeup(at(10, 44, 59), 15), at(10, 45, 5))

    def test_before_buffer_elapsed_same_boundary_still_pending(self):
        self.assertEqual(next_bar_close_wakeup(at(9, 30, 3), 15), at(9, 30, 5))

    def test_after_buffer_moves_to_following_boundary(self):
        self.assertEqual(next_bar_close_wakeup(at(9, 30, 5), 15), at(9, 45, 5))
        self.assertEqual(next_bar_close_wakeup(at(9, 30, 6), 15), at(9, 45, 5))

    def test_pre_open_targets_first_bar_close(self):
        self.assertEqual(next_bar_close_wakeup(at(8, 0), 15), at(9, 30, 5))
        self.assertEqual(next_bar_close_wakeup(at(9, 15), 15), at(9, 30, 5))

    def test_last_bar_close_included_then_none_after_session(self):
        self.assertEqual(next_bar_close_wakeup(at(15, 20), 15), at(15, 30, 5))
        self.assertIsNone(next_bar_close_wakeup(at(15, 31), 15))
        self.assertIsNone(next_bar_close_wakeup(at(18, 0), 15))

    def test_grid_is_anchored_at_0915_for_hourly_bars(self):
        self.assertEqual(next_bar_close_wakeup(at(9, 20), 60), at(10, 15, 5))
        self.assertEqual(next_bar_close_wakeup(at(10, 16), 60), at(11, 15, 5))

    def test_five_minute_bars(self):
        self.assertEqual(next_bar_close_wakeup(at(9, 31), 5), at(9, 35, 5))

    def test_naive_datetime_treated_as_ist(self):
        naive = datetime(2026, 11, 25, 9, 20)
        self.assertEqual(next_bar_close_wakeup(naive, 15), at(9, 30, 5))

    def test_other_timezone_is_converted(self):
        utc = pytz.utc.localize(datetime(2026, 11, 25, 3, 50))  # 09:20 IST
        self.assertEqual(next_bar_close_wakeup(utc, 15), at(9, 30, 5))


class TestSecondsUntilNextCycle(unittest.TestCase):
    def test_fixed_rate_not_drifting_with_cycle_duration(self):
        # 20 s cycle, 60 s poll: next cycle 40 s after the cycle ends (old: 60 s).
        self.assertAlmostEqual(seconds_until_next_cycle(at(10, 0), at(10, 0, 20), 60, None), 40.0)

    def test_bar_close_wakeup_beats_regular_tick(self):
        # start 09:29:30; regular tick 09:30:30; bar close wake-up 09:30:05.
        wait = seconds_until_next_cycle(at(9, 29, 30), at(9, 29, 40), 60, 15)
        self.assertAlmostEqual(wait, 25.0)

    def test_regular_tick_wins_when_earlier_than_boundary(self):
        wait = seconds_until_next_cycle(at(9, 20), at(9, 20, 10), 60, 15)
        self.assertAlmostEqual(wait, 50.0)

    def test_align_flag_off_ignores_bars(self):
        wait = seconds_until_next_cycle(
            at(9, 29, 30), at(9, 29, 40), 60, 15, align_to_bar_close=False
        )
        self.assertAlmostEqual(wait, 50.0)

    def test_overrun_idles_briefly_instead_of_back_to_back(self):
        self.assertEqual(seconds_until_next_cycle(at(10, 0), at(10, 1, 30), 60, 15), 10.0)
        self.assertEqual(seconds_until_next_cycle(at(10, 0), at(10, 0, 30), 5, None), 5.0)

    def test_after_close_only_regular_cadence(self):
        wait = seconds_until_next_cycle(at(16, 0), at(16, 0, 5), 60, 15)
        self.assertAlmostEqual(wait, 55.0)

    def test_never_waits_beyond_poll_interval_property(self):
        rng = random.Random(7)
        base = at(9, 0)
        for _ in range(500):
            start = base + timedelta(seconds=rng.uniform(0, 7 * 3600))
            duration = rng.uniform(0, 90)
            poll = rng.choice([5, 30, 60, 120])
            bar = rng.choice([None, 5, 15, 60])
            wait = seconds_until_next_cycle(start, start + timedelta(seconds=duration), poll, bar)
            self.assertGreaterEqual(wait, 0.0)
            self.assertLessEqual(wait, poll + 1e-6)
            # Next cycle starts no later than the old schedule (end of cycle + poll).
            self.assertLessEqual(duration + wait, duration + poll + 1e-6)


class TestWaitSlices(unittest.TestCase):
    def test_zero_or_negative_wait_yields_nothing(self):
        with patch("time.sleep") as sleeper:
            self.assertEqual(list(wait_slices(0)), [])
            self.assertEqual(list(wait_slices(-3)), [])
        sleeper.assert_not_called()

    def test_slice_count_matches_legacy_poll_cadence(self):
        with patch("time.sleep", return_value=None):
            self.assertEqual(len(list(wait_slices(60))), 30)
            self.assertEqual(len(list(wait_slices(2))), 1)
            self.assertEqual(len(list(wait_slices(1))), 1)
            self.assertEqual(len(list(wait_slices(5))), 3)

    def test_sleeps_are_capped_to_slice_and_remaining(self):
        slept = []
        with patch("time.sleep", side_effect=slept.append):
            list(wait_slices(5, slice_seconds=2))
        self.assertTrue(all(0 < s <= 2 for s in slept))

    def test_deadline_stops_early_when_clock_runs_fast(self):
        ticks = iter([0.0, 0.0, 2.0, 4.0, 100.0, 200.0])
        with (
            patch("time.sleep", return_value=None),
            patch.object(scheduling.time, "monotonic", side_effect=lambda: next(ticks)),
        ):
            n = len(list(wait_slices(60)))
        self.assertLess(n, 30)


class TestLoopsUseScheduler(unittest.TestCase):
    def test_intraday_loop_passes_bar_minutes_and_cycle_start(self):
        import src.intraday.agent as agent_mod

        agent = agent_mod.TradingAgent(mode="TEST", strategy_name="Consensus", interval="15m")
        agent.notifier.poll_commands = MagicMock(return_value=[])
        agent.run_cycle = MagicMock()
        seen = {}

        def fake_wait(cycle_start, now, poll, bar_minutes, **kw):
            seen.update(cycle_start=cycle_start, now=now, poll=poll, bar=bar_minutes, kw=kw)
            return 4.0

        with (
            patch.object(agent_mod, "seconds_until_next_cycle", side_effect=fake_wait),
            patch("time.sleep", return_value=None),
        ):
            agent.run_continuous_loop(poll_interval_seconds=60, ignore_hours=True, max_cycles=2)

        self.assertEqual(seen["bar"], 15)
        self.assertEqual(seen["poll"], 60)
        self.assertLessEqual(seen["cycle_start"], seen["now"])
        self.assertTrue(seen["kw"]["align_to_bar_close"])
        # 4 s wait -> 2 slices -> 2 command polls per gap, 1 gap before max_cycles stop.
        self.assertEqual(agent.notifier.poll_commands.call_count, 2)

    def test_telegram_commands_still_polled_every_slice(self):
        import src.intraday.agent as agent_mod

        agent = agent_mod.TradingAgent(mode="TEST", strategy_name="Consensus")
        agent.notifier.poll_commands = MagicMock(return_value=[])
        agent.run_cycle = MagicMock()
        with (
            patch.object(agent_mod, "seconds_until_next_cycle", return_value=10.0),
            patch("time.sleep", return_value=None),
        ):
            agent.run_continuous_loop(poll_interval_seconds=60, ignore_hours=True, max_cycles=1)
            self.assertEqual(agent.notifier.poll_commands.call_count, 0)  # stops before waiting
            agent.run_continuous_loop(poll_interval_seconds=60, ignore_hours=True, max_cycles=2)
        self.assertEqual(agent.notifier.poll_commands.call_count, 5)

    def test_swing_loop_uses_fixed_rate_without_bar_alignment(self):
        import src.swing.swing_engine as swing_mod

        notifier = MagicMock()
        notifier.poll_commands.return_value = []
        calls = []

        def fake_wait(cycle_start, now, poll, bar_minutes, **kw):
            calls.append(bar_minutes)
            return 2.0

        with (
            patch.object(swing_mod, "get_telegram_notifier", return_value=notifier),
            patch.object(swing_mod, "send_telegram_alert"),
            patch.object(swing_mod, "install_crash_and_signal_handlers"),
            patch.object(swing_mod, "log_event"),
            patch.object(swing_mod, "seconds_until_next_cycle", side_effect=fake_wait),
            patch("time.sleep", return_value=None),
        ):
            engine = swing_mod.SwingTradingEngine(mode="TEST", kite_client=MagicMock())
            engine.run_cycle = MagicMock(return_value={"status": "ok"})
            engine.run_continuous_loop(poll_interval_seconds=60, ignore_hours=True, max_cycles=2)
        self.assertEqual(calls, [None])


if __name__ == "__main__":
    unittest.main()
