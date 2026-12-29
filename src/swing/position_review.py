"""
Shared Daily Position Health Review for Swing Momentum (Zero Live/Backtest Drift).

Replaces arbitrary fixed ``max_holding_days`` / ``failure_stop_days`` cutoffs with a
single daily evidence-based review called identically by:
  - ``src.swing.swing_engine.SwingTradingEngine`` (live & PAPER)
  - ``src.swing.backtester.SwingBacktester``
  - ``src.swing.backtester.SwingPortfolioBacktester``

There is intentionally NO ``max_holding_days`` ceiling in dynamic mode: a healthy
position holding structure (above its 20-EMA), momentum (ADX), and ATR-scaled progress
is allowed to stay open indefinitely until Target 1, Target 2, stop-loss, or trailing
EMA exits it. Stagnant/broken breakouts exit once their health score stays below
``exit_score_threshold`` for ``exit_confirm_days`` consecutive trading sessions.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class PositionReviewResult:
    """Result of one daily dynamic position health check."""

    should_exit: bool
    score: float
    weak_streak: int
    reason: str
    details: dict[str, Any]


def evaluate_daily_position_health(
    *,
    entry_price: float,
    close_price: float,
    bars_held: int,
    target_1_hit: bool,
    structure_ema: float,
    atr: float,
    adx: float,
    prev_weak_streak: int = 0,
    grace_bars: int = 3,
    atr_pace_mult: float = 0.5,
    exit_score_threshold: float = 40.0,
    exit_confirm_days: int = 2,
) -> PositionReviewResult:
    """
    Scores an open ``STAGE2_BREAKOUT`` position on a 0–100 scale using live market data.

    Components:
      1. Structure integrity (30 pts): ``close >= structure_ema`` (default 20-EMA).
      2. ATR-scaled progress pace (30 pts): progress vs ``(bars_held / 5) * atr_pace_mult * atr``.
      3. Return cushion (20 pts): full 20 pts at/above entry; decays linearly to 0 at -4%.
      4. Trend strength (20 pts): ``adx >= 25`` (20 pts), ``20 <= adx < 25`` (10 pts), else 0.

    Returns ``should_exit=True`` only after ``grace_bars`` trading sessions, while
    ``target_1_hit`` is ``False``, when ``score < exit_score_threshold`` for
    ``exit_confirm_days`` consecutive sessions.
    """
    if target_1_hit:
        return PositionReviewResult(
            should_exit=False,
            score=100.0,
            weak_streak=0,
            reason="",
            details={"skipped": "target_1_hit"},
        )

    if bars_held < max(0, int(grace_bars)):
        return PositionReviewResult(
            should_exit=False,
            score=100.0,
            weak_streak=0,
            reason="",
            details={"skipped": "grace_period", "bars_held": bars_held, "grace_bars": grace_bars},
        )

    ep = max(1e-9, float(entry_price))
    cp = float(close_price)
    ema = float(structure_ema) if structure_ema and structure_ema > 0 else cp
    eff_atr = float(atr) if atr and atr > 0 else ep * 0.02
    eff_adx = float(adx) if adx is not None else 0.0

    # 1. Structure integrity (30 pts)
    above_structure = cp >= ema
    structure_pts = 30.0 if above_structure else 0.0

    # 2. ATR-scaled progress pace (30 pts)
    expected_gain = max(1e-9, (max(1, bars_held) / 5.0) * float(atr_pace_mult) * eff_atr)
    actual_gain = cp - ep
    pace_ratio = max(0.0, min(1.0, actual_gain / expected_gain))
    pace_pts = 30.0 * pace_ratio

    # 3. Positive return cushion (20 pts)
    ret_pct = (cp - ep) / ep
    if ret_pct >= 0.0:
        return_pts = 20.0
    else:
        return_pts = max(0.0, 20.0 * (1.0 + ret_pct / 0.04))

    # 4. Trend strength / ADX (20 pts)
    if eff_adx >= 25.0:
        trend_pts = 20.0
    elif eff_adx >= 20.0:
        trend_pts = 10.0
    else:
        trend_pts = 0.0

    score = round(structure_pts + pace_pts + return_pts + trend_pts, 1)
    is_weak = score < float(exit_score_threshold)
    weak_streak = (int(prev_weak_streak) + 1) if is_weak else 0
    confirm_needed = max(1, int(exit_confirm_days))
    should_exit = weak_streak >= confirm_needed

    reason = ""
    if should_exit:
        reason = (
            f"Dynamic Health Exit (Score {score:.1f} < {float(exit_score_threshold):.1f} "
            f"for {weak_streak}d | Held {bars_held}d | Ret {ret_pct * 100:+.1f}% | "
            f"EMA={ema:.2f} | ADX={eff_adx:.1f})"
        )

    return PositionReviewResult(
        should_exit=should_exit,
        score=score,
        weak_streak=weak_streak,
        reason=reason,
        details={
            "structure_pts": round(structure_pts, 1),
            "pace_pts": round(pace_pts, 1),
            "return_pts": round(return_pts, 1),
            "trend_pts": round(trend_pts, 1),
            "above_structure": above_structure,
            "ret_pct": round(ret_pct * 100.0, 2),
            "expected_gain": round(expected_gain, 2),
            "actual_gain": round(actual_gain, 2),
            "bars_held": bars_held,
            "weak_streak": weak_streak,
        },
    )
