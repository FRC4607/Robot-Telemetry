"""Trend statistics for comparing one metric across log sessions.

Pure functions on lists of numbers, oldest first.  Nothing here knows about
the database; trend_report.py feeds it metric history.

Method (from the review): compare the newest session with a rolling
baseline using a robust z-score (median and MAD, so one wild match does not
move the baseline), and test the recent sessions for monotonic drift with
Theil-Sen slope and the Mann-Kendall test.  With too little history the
answer is "learning", never "ok".
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Sequence

import numpy as np

MAD_TO_SIGMA = 1.4826


@dataclass(frozen=True)
class TrendResult:
    state: str                 # "learning", "ok", "warning", "critical"
    reason: str
    n: int                     # sessions used, including the newest
    latest: Optional[float]
    baseline: Optional[float]  # median of the earlier sessions
    z: Optional[float]         # robust z of the newest session
    slope: Optional[float]     # Theil-Sen slope, units per session
    p_value: Optional[float]   # Mann-Kendall two-sided p


def robust_z(history: Sequence[float], value: float, min_scale: float = 0.0) -> float:
    """(value - median) / (1.4826 * MAD) against `history`.

    When the history has no spread (MAD 0), the scale falls back to
    `min_scale`, then to 1% of the median's magnitude, so identical history
    does not turn a tiny change into an infinite score.
    """
    arr = np.asarray(history, dtype=float)
    median = float(np.median(arr))
    scale = MAD_TO_SIGMA * float(np.median(np.abs(arr - median)))
    if scale <= 0:
        scale = max(min_scale, 0.01 * abs(median))
    if scale <= 0:
        return 0.0 if value == median else math.copysign(math.inf, value - median)
    return (value - median) / scale


def theil_sen_slope(values: Sequence[float]) -> float:
    """Median of all pairwise slopes, per step."""
    y = np.asarray(values, dtype=float)
    n = len(y)
    if n < 2:
        return 0.0
    i, j = np.triu_indices(n, k=1)
    return float(np.median((y[j] - y[i]) / (j - i)))


def mann_kendall(values: Sequence[float]) -> tuple[float, float]:
    """Mann-Kendall trend test.  Returns (z, two-sided p) with tie correction."""
    y = np.asarray(values, dtype=float)
    n = len(y)
    if n < 3:
        return 0.0, 1.0
    i, j = np.triu_indices(n, k=1)
    s = float(np.sum(np.sign(y[j] - y[i])))
    _, counts = np.unique(y, return_counts=True)
    ties = float(np.sum(counts * (counts - 1) * (2 * counts + 5)))
    var = (n * (n - 1) * (2 * n + 5) - ties) / 18.0
    if var <= 0:
        return 0.0, 1.0
    if s > 0:
        z = (s - 1) / math.sqrt(var)
    elif s < 0:
        z = (s + 1) / math.sqrt(var)
    else:
        z = 0.0
    return z, math.erfc(abs(z) / math.sqrt(2))


def evaluate(
    values: Sequence[float],
    baseline_window: int = 15,
    min_sessions: int = 6,
    z_warning: float = 3.0,
    z_critical: float = 5.0,
    drift_window: int = 10,
    drift_p: float = 0.05,
    min_scale: float = 0.0,
) -> TrendResult:
    """Judge the newest value of a metric against its own history.

    values: one number per session, oldest first, newest last.
    - fewer than min_sessions values: "learning"
    - |z| above z_critical: "critical"
    - |z| above z_warning on the newest two sessions in a row: "warning"
    - a significant monotonic drift over the last drift_window sessions: "warning"
    """
    clean = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    n = len(clean)
    if n == 0:
        return TrendResult("learning", "no numeric history", 0, None, None, None, None, None)
    latest = clean[-1]
    if n < min_sessions:
        return TrendResult("learning", f"{n} of {min_sessions} sessions needed", n, latest, None, None, None, None)

    history = clean[-(baseline_window + 1):-1]
    baseline = float(np.median(history))
    z = robust_z(history, latest, min_scale)

    recent = clean[-drift_window:]
    slope = theil_sen_slope(recent)
    _, p_value = mann_kendall(recent)

    if abs(z) > z_critical:
        return TrendResult("critical", f"newest session is {z:+.1f} robust sigma from baseline", n, latest, baseline, z, slope, p_value)

    # Two in a row: score the previous session against the history before it.
    prev_history = clean[-(baseline_window + 2):-2]
    if abs(z) > z_warning and len(prev_history) >= min_sessions - 2:
        prev_z = robust_z(prev_history, clean[-2], min_scale)
        if abs(prev_z) > z_warning and math.copysign(1, prev_z) == math.copysign(1, z):
            return TrendResult("warning", f"two sessions in a row beyond {z_warning:g} robust sigma ({prev_z:+.1f}, {z:+.1f})", n, latest, baseline, z, slope, p_value)

    if len(recent) >= min_sessions and p_value < drift_p and slope != 0:
        return TrendResult("warning", f"drifting {slope:+.3g} per session over the last {len(recent)} (p={p_value:.3f})", n, latest, baseline, z, slope, p_value)

    return TrendResult("ok", "within baseline", n, latest, baseline, z, slope, p_value)
