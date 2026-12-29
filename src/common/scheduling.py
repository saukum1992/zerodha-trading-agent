"""
Cycle scheduling for the continuous trading loops.

Problems with ``run_cycle(); sleep(poll_interval)``:
  * Drift: the real period is ``poll_interval + cycle_duration``.
  * Latency: with closed-candle signals, a 15m bar that closes at 09:30:00 may not be acted
    on until up to a full poll interval later.

``seconds_until_next_cycle`` fixes both without ever *reducing* monitoring frequency: the next
cycle is the earlier of ``cycle_start + poll_interval`` (fixed-rate, no drift) and
``bar_close + buffer`` (so a freshly closed candle is evaluated promptly). Stops, the kill-switch
and exits keep their existing cadence; at most one extra cycle runs per bar.
"""

import math
import re
import time
from collections.abc import Iterator
from datetime import datetime, timedelta

import pytz

IST = pytz.timezone("Asia/Kolkata")

# NSE cash session: first bar opens 09:15 IST, last bar closes 15:30 IST.
SESSION_OPEN_HHMM = (9, 15)
SESSION_CLOSE_HHMM = (15, 30)

# Wait this long after a bar boundary before expecting the broker to serve the closed candle.
BAR_CLOSE_BUFFER_SEC = 5.0
# If a cycle overruns the poll interval, idle at least this long (capped by poll interval)
# instead of starting the next cycle back-to-back.
OVERRUN_IDLE_SEC = 10.0

# Controlled via config.toml ([trading].align_to_bar_close -> config.ALIGN_TO_BAR_CLOSE).

_MINUTE_INTERVAL_RE = re.compile(r"^\s*(\d+)\s*(m|min|minute)\s*$", re.IGNORECASE)


def bar_minutes_from_interval(interval: str | None) -> int | None:
    """``"15m" -> 15``, ``"1h"/"60m" -> 60``; daily/weekly or unparseable -> ``None``."""
    if not interval:
        return None
    text = interval.strip().lower()
    if text in ("1h", "60min"):
        return 60
    m = _MINUTE_INTERVAL_RE.match(text)
    if not m:
        return None
    minutes = int(m.group(1))
    return minutes if minutes > 0 else None


def _to_ist(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return IST.localize(dt)
    return dt.astimezone(IST)


def next_bar_close_wakeup(
    after: datetime, bar_minutes: int, buffer_sec: float = BAR_CLOSE_BUFFER_SEC
) -> datetime | None:
    """
    Earliest ``bar_close + buffer`` strictly later than ``after`` within today's NSE session,
    or ``None`` if no such moment remains. Bar closes sit on a grid anchored at 09:15 IST.
    """
    after_ist = _to_ist(after)
    anchor = after_ist.replace(
        hour=SESSION_OPEN_HHMM[0], minute=SESSION_OPEN_HHMM[1], second=0, microsecond=0
    )
    session_close = after_ist.replace(
        hour=SESSION_CLOSE_HHMM[0], minute=SESSION_CLOSE_HHMM[1], second=0, microsecond=0
    )
    bar = timedelta(minutes=bar_minutes)
    buffer = timedelta(seconds=buffer_sec)

    elapsed = after_ist - anchor - buffer
    k = max(1, math.floor(elapsed / bar) + 1)
    boundary = anchor + k * bar
    if boundary > session_close:
        return None
    return boundary + buffer


def seconds_until_next_cycle(
    cycle_start: datetime,
    now: datetime,
    poll_interval_sec: float,
    bar_minutes: int | None = None,
    *,
    align_to_bar_close: bool = True,
    buffer_sec: float = BAR_CLOSE_BUFFER_SEC,
) -> float:
    """
    Seconds to wait (>= 0) before starting the next cycle.

    Next cycle = min(cycle_start + poll_interval, next bar close + buffer). If that moment has
    already passed (the cycle overran), wait ``min(poll_interval, OVERRUN_IDLE_SEC)`` rather
    than running back-to-back.
    """
    poll = max(0.0, float(poll_interval_sec))
    target = _to_ist(cycle_start) + timedelta(seconds=poll)
    if align_to_bar_close and bar_minutes:
        bar_wakeup = next_bar_close_wakeup(cycle_start, bar_minutes, buffer_sec)
        if bar_wakeup is not None and bar_wakeup < target:
            target = bar_wakeup

    wait = (target - _to_ist(now)).total_seconds()
    if wait <= 0:
        return min(poll, OVERRUN_IDLE_SEC)
    return wait


def wait_slices(wait_seconds: float, slice_seconds: float = 2.0) -> Iterator[None]:
    """
    Sleeps up to ``wait_seconds`` in slices, yielding after each so the caller can poll
    Telegram commands / auth callbacks between sleeps (same cadence as before: every ~2 s).

    Bounded by both a monotonic deadline and an iteration cap, so a stalled or jumping clock
    can never extend the wait.
    """
    if wait_seconds <= 0:
        return
    deadline = time.monotonic() + wait_seconds
    # Same poll count as the previous fixed ``poll_interval // 2`` loop: one per slice.
    max_iterations = max(1, int(math.ceil(wait_seconds / slice_seconds)))
    for _ in range(max_iterations):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(slice_seconds, remaining))
        yield
