"""Signal helpers shared by metric groups and detectors.

Every series here is indexed by the wpilog record timestamp in microseconds,
sorted and unique (metric_cache guarantees that).  Windows are expressed in
seconds, never in sample counts, so a 4 Hz signal and a 250 Hz signal are
treated the same way.
"""

from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from metric_cache import get_derived_cached, get_keys_cached, get_raw_cached

US = 1_000_000.0
Interval = Tuple[int, int]  # (start_us, end_us)


# ── Rolling windows ───────────────────────────────────────────────────────────
def time_rolling(series: pd.Series, window_s: float, how: str = "mean") -> pd.Series:
    """Trailing time-window statistic.  `how` is "mean", "max" or "min".

    The window covers (t - window_s, t].  The first samples of a log see a
    shorter window; that is accepted rather than dropping them.
    """
    if series.empty:
        return series
    td_index = pd.to_timedelta(series.index.to_numpy(), unit="us")
    rolled = pd.Series(series.to_numpy(dtype=float), index=td_index).rolling(
        pd.Timedelta(seconds=window_s), min_periods=1
    )
    out = getattr(rolled, how)()
    return pd.Series(out.to_numpy(), index=series.index)


def smoothed_max(series: pd.Series, window_s: float) -> float:
    return float(time_rolling(series, window_s, "mean").max())


def smoothed_min(series: pd.Series, window_s: float) -> float:
    return float(time_rolling(series, window_s, "mean").min())


def edge_mean(series: pd.Series, window_s: float, at_end: bool = False) -> float:
    """Mean of the first (or last) window_s seconds of a series."""
    if series.empty:
        return float("nan")
    idx = series.index.to_numpy()
    if at_end:
        sel = idx >= idx[-1] - window_s * US
    else:
        sel = idx <= idx[0] + window_s * US
    return float(series.to_numpy()[sel].mean())


# ── Boolean flags ─────────────────────────────────────────────────────────────
def active_intervals(series: pd.Series) -> List[Interval]:
    """Intervals during which a 0/1 flag is set.

    An interval starts at the first sample that reads active and ends at the
    first sample that reads clear again (or at the last sample of the series).
    A flag that is already set on its first sample counts as one interval.
    """
    if series.empty:
        return []
    active = series.to_numpy() != 0
    if not active.any():
        return []
    ts = series.index.to_numpy()
    padded = np.concatenate(([False], active, [False]))
    change = np.diff(padded.astype(np.int8))
    starts = np.flatnonzero(change == 1)
    ends = np.flatnonzero(change == -1)  # index of first clear sample after the run
    out: List[Interval] = []
    for s, e in zip(starts, ends):
        end_ts = ts[e] if e < len(ts) else ts[-1]
        out.append((int(ts[s]), int(end_ts)))
    return out


def rising_edges(series: pd.Series, include_initial: bool = True) -> List[int]:
    """Timestamps where a 0/1 flag goes from clear to set."""
    intervals = active_intervals(series)
    if not include_initial and intervals and intervals[0][0] == int(series.index[0]):
        intervals = intervals[1:]
    return [s for s, _ in intervals]


def below_intervals(series: pd.Series, threshold: float) -> List[Interval]:
    """Intervals during which a series is below a threshold."""
    if series.empty:
        return []
    return active_intervals(pd.Series((series.to_numpy() < threshold).astype(float), index=series.index))


def total_seconds(intervals: Sequence[Interval]) -> float:
    return float(sum(e - s for s, e in intervals)) / US


def clip_intervals(intervals: Sequence[Interval], windows: Optional[Sequence[Interval]]) -> List[Interval]:
    """Intersect intervals with a set of windows.  windows=None means no clipping."""
    if windows is None:
        return list(intervals)
    out: List[Interval] = []
    for s, e in intervals:
        for ws, we in windows:
            lo, hi = max(s, ws), min(e, we)
            if hi > lo or (s == e and ws <= s <= we):
                out.append((lo, hi))
    return out


def in_windows(ts_us: int, windows: Optional[Sequence[Interval]]) -> bool:
    if windows is None:
        return True
    return any(ws <= ts_us <= we for ws, we in windows)


def mask_in_windows(index: np.ndarray, windows: Optional[Sequence[Interval]]) -> np.ndarray:
    """Boolean mask of timestamps that fall inside any window."""
    if windows is None:
        return np.ones(len(index), dtype=bool)
    mask = np.zeros(len(index), dtype=bool)
    for ws, we in windows:
        mask |= (index >= ws) & (index <= we)
    return mask


# ── Enable state ──────────────────────────────────────────────────────────────
_ENABLED_STRINGS = {"enabled", "enable", "true", "1"}


def _to_enabled(values: np.ndarray) -> np.ndarray:
    """Map RobotEnable / DeviceEnable samples to booleans.

    Phoenix 6 defines RobotEnableValue.Enabled = 1 and Disabled = 0.  owlet may
    export the enum as a number or as its name, so both are accepted.
    """
    out = np.zeros(len(values), dtype=bool)
    for i, v in enumerate(values):
        if isinstance(v, str):
            out[i] = v.strip().lower() in _ENABLED_STRINGS
        else:
            try:
                out[i] = float(v) != 0.0
            except (TypeError, ValueError):
                out[i] = False
    return out


def _build_enable_series(df: pd.DataFrame) -> Optional[pd.Series]:
    best: Optional[pd.Series] = None
    for key in get_keys_cached(df):
        if not str(key).endswith("/RobotEnable"):
            continue
        raw = get_raw_cached(df, key)
        if best is None or len(raw) > len(best):
            best = raw
    if best is None or best.empty:
        return None
    return pd.Series(_to_enabled(best.to_numpy()).astype(float), index=best.index)


def robot_enable_series(df: pd.DataFrame) -> Optional[pd.Series]:
    """0/1 robot-enable series from the device that reported it most often.

    Returns None when no device logged RobotEnable; callers then treat the
    enable state as unknown and do not gate on it.
    """
    return get_derived_cached(df, "robot_enable_series", _build_enable_series)


def enabled_windows(df: pd.DataFrame) -> Optional[List[Interval]]:
    """Enabled intervals, or None when the log carries no RobotEnable signal."""
    series = robot_enable_series(df)
    if series is None:
        return None
    return active_intervals(series)


# ── Resampling ────────────────────────────────────────────────────────────────
def make_grid(start_us: int, end_us: int, step_s: float) -> np.ndarray:
    step = int(step_s * US)
    if end_us <= start_us:
        return np.array([start_us], dtype=np.int64)
    return np.arange(start_us, end_us + 1, step, dtype=np.int64)


def resample(series: pd.Series, grid_us: np.ndarray, max_gap_s: Optional[float] = None) -> np.ndarray:
    """Linear interpolation onto a grid.  Points outside the series, or (when
    max_gap_s is given) inside a gap longer than max_gap_s, become NaN."""
    if series.empty:
        return np.full(len(grid_us), np.nan)
    ts = series.index.to_numpy().astype(np.int64)
    vals = series.to_numpy(dtype=float)
    out = np.interp(grid_us, ts, vals, left=np.nan, right=np.nan)
    if max_gap_s is not None and len(ts) > 1:
        pos = np.searchsorted(ts, grid_us, side="right")
        pos = np.clip(pos, 1, len(ts) - 1)
        gap = ts[pos] - ts[pos - 1]
        out[gap > max_gap_s * US] = np.nan
    return out


def fmt_time(ts_us: int) -> str:
    """Log-relative time for operator messages, e.g. "t=42.3s"."""
    return f"t={ts_us / US:.1f}s"
