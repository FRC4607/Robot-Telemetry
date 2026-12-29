"""
Odometry / drivetrain state metrics for FRC 4607, 2026 (second robot).
Uses DriveState/Pose, DriveState/ModuleStates, DriveState/ModuleTargets,
and DriveState/OdometryPeriod from the Telemetry class output.
"""

from typing import Callable, Dict, Tuple
import pandas as pd
import numpy as np
import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from config.device_map import SWERVE_SPEED_AT_12V
from config.metric_thresholds import get_threshold, high_is_bad
from metric_cache import get_array_cached, get_array_series_cached, get_numeric_cached
from analysis.signals import smoothed_max

pd.options.mode.chained_assignment = None


def _get_numeric(df: pd.DataFrame, key: str) -> pd.Series:
    return get_numeric_cached(df, key)


def _get_array(df: pd.DataFrame, key: str) -> list:
    """Get rows whose Value is an ndarray (DriveState signals)."""
    return get_array_cached(df, key)


def defineMetrics() -> Dict[str, Callable[[pd.DataFrame], Tuple[int, str]]]:
    return {
        "Total Distance": _total_distance,
        "Max Robot Speed": _max_robot_speed,
        "Odo Update Rate": _odo_update_rate,
        "Swerve Tracking Error": _swerve_tracking_error,
    }


def _pose_steps(df: pd.DataFrame):
    """Per-step distance (m), dt (s), speed (m/s) and a mask of pose resets.

    Speeds use the real time between pose samples, not an assumed 4 ms.  A
    step that implies more than pose_reset_speed_factor x the drivetrain's top
    speed is a pose reset (vision correction or resetPose), not motion.
    """
    series = get_array_series_cached(df, "DriveState/Pose")
    poses = [p for p in series.to_numpy() if len(p) >= 2]
    if len(poses) < 2:
        return None
    ts = np.array([t for t, p in zip(series.index.to_numpy(), series.to_numpy()) if len(p) >= 2], dtype=np.int64)
    xy = np.array([[p[0], p[1]] for p in poses], dtype=float)
    dist = np.hypot(np.diff(xy[:, 0]), np.diff(xy[:, 1]))
    dt = np.diff(ts) / 1_000_000.0
    with np.errstate(divide="ignore", invalid="ignore"):
        speed = np.where(dt > 0, dist / dt, np.inf)
    factor = float(get_threshold("odometry.pose_reset_speed_factor", 2.0))
    reset = ~np.isfinite(speed) | (speed > factor * SWERVE_SPEED_AT_12V)
    reset &= dist > 0
    return ts[1:], dist, speed, reset


def _total_distance(df: pd.DataFrame) -> Tuple[int, str]:
    """Total distance traveled on the field from odometry pose (meters), pose resets excluded."""
    steps = _pose_steps(df)
    if steps is None:
        return -1, "signal not in log: DriveState/Pose"
    _, dist, _, reset = steps
    total = float(dist[~reset].sum())

    # A normal match has roughly 20-80m of movement
    warning_below = float(get_threshold("odometry.total_distance_m_warning_below", 5.0))
    stoplight = 1 if total < warning_below else 0
    resets = int(reset.sum())
    return stoplight, f"{total:.1f} m" + (f" ({resets} pose reset(s) excluded)" if resets else "")


def _max_robot_speed(df: pd.DataFrame) -> Tuple[int, str]:
    """Maximum robot speed on the field (m/s) from pose deltas, averaged over the current window."""
    steps = _pose_steps(df)
    if steps is None or len(steps[0]) < 10:
        return -1, "signal not in log: DriveState/Pose" if steps is None else "insufficient_data"
    ts, _, speed, reset = steps
    moving = pd.Series(speed[~reset], index=ts[~reset])
    if len(moving) < 2:
        return -1, "insufficient_data"
    max_speed = smoothed_max(moving, float(get_threshold("shared.current_window_s", 0.2)))
    return 0, f"{max_speed:.2f} m/s"


def _odo_update_rate(df: pd.DataFrame) -> Tuple[int, str]:
    """Odometry update period: average rate, 99th percentile and stall count.

    Judged on the 99th percentile and on the number of stalls (periods above
    period_factor x the median), not on the single worst sample, which fires
    on one scheduler hiccup.
    """
    data = _get_numeric(df, "DriveState/OdometryPeriod")
    if data.empty:
        return -1, "signal not in log: DriveState/OdometryPeriod"
    if len(data) < 10:
        return -1, "insufficient_data"

    periods_ms = data.to_numpy() * 1000
    avg_ms = float(periods_ms.mean())
    p99_ms = float(np.percentile(periods_ms, 99))
    max_ms = float(periods_ms.max())
    avg_hz = 1000.0 / avg_ms if avg_ms > 0 else 0
    factor = float(get_threshold("odometry.odo_stall.period_factor", 3.0))
    stalls = int((periods_ms > factor * float(np.median(periods_ms))).sum())

    warning = float(get_threshold("odometry.odo_update_p99_ms.warning", 12.0))
    critical = float(get_threshold("odometry.odo_update_p99_ms.critical", 20.0))
    stoplight = high_is_bad(p99_ms, warning, critical)
    stall_warning = float(get_threshold("odometry.odo_stall.warning", 5))
    stall_critical = float(get_threshold("odometry.odo_stall.critical", 50))
    stoplight = max(stoplight, high_is_bad(float(stalls), stall_warning, stall_critical))
    return stoplight, f"{avg_hz:.0f} Hz avg, p99 {p99_ms:.1f} ms, {stalls} stall(s), worst {max_ms:.1f} ms", p99_ms, "ms"


def _swerve_tracking_error(df: pd.DataFrame) -> Tuple[int, str]:
    """RMS error between ModuleStates (actual) and ModuleTargets (commanded).

    Each array is [angle0, speed0, angle1, speed1, angle2, speed2, angle3, speed3]
    in radians and m/s. We compute speed tracking error as the RMS of
    (actual_speed - target_speed) across all 4 modules during active driving.
    """
    states = _get_array(df, "DriveState/ModuleStates")
    targets = _get_array(df, "DriveState/ModuleTargets")
    if len(states) < 10 or len(targets) < 10:
        return -1, "signal not in log: DriveState/ModuleStates or ModuleTargets"

    n = min(len(states), len(targets))
    speed_errors = []
    for i in range(n):
        s, t = states[i], targets[i]
        if len(s) < 8 or len(t) < 8:
            continue
        # Extract speed values (indices 1, 3, 5, 7)
        for j in [1, 3, 5, 7]:
            target_speed = t[j]
            actual_speed = s[j]
            # Only count when the robot is actually commanded to move
            if abs(target_speed) > 0.1:
                speed_errors.append((actual_speed - target_speed) ** 2)

    if not speed_errors:
        return 0, "no commanded motion"

    rms = float(np.sqrt(np.mean(speed_errors)))
    # Threshold: <0.2 m/s RMS is great, >0.5 is concerning, >1.0 is bad
    warning = float(get_threshold("odometry.swerve_tracking_rms_mps.warning", 1.5))
    critical = float(get_threshold("odometry.swerve_tracking_rms_mps.critical", 3.0))
    stoplight = high_is_bad(rms, warning, critical)
    return stoplight, f"{rms:.3f} m/s RMS"
