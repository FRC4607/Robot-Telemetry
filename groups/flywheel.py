"""
Flywheel metrics for FRC 4607, 2026 (second robot).
Left Flywheel: TalonFX IDs 4 (leader) & 5 (follower, opposed).
Right Flywheel: TalonFX IDs 19 (leader) & 18 (follower, opposed).
VelocityTorqueCurrentFOC, kMaxAmperage=80.
"""

from typing import Callable, Dict, Tuple
import pandas as pd
import numpy as np
import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from config.device_map import (
    LEFT_FLYWHEEL_MOTOR1, LEFT_FLYWHEEL_MOTOR2, LEFT_FLYWHEEL_MAX_AMPERAGE,
    RIGHT_FLYWHEEL_MOTOR1, RIGHT_FLYWHEEL_MOTOR2, RIGHT_FLYWHEEL_MAX_AMPERAGE,
    talon_key,
)
from config.metric_thresholds import get_threshold, high_is_bad
from metric_cache import get_numeric_cached
from analysis.common import current_window_s, missing, voltage_window_s
from analysis.signals import smoothed_max, smoothed_min

pd.options.mode.chained_assignment = None

FLYWHEELS = {
    "Left": {
        "leader": LEFT_FLYWHEEL_MOTOR1,
        "follower": LEFT_FLYWHEEL_MOTOR2,
        "max_amp": LEFT_FLYWHEEL_MAX_AMPERAGE,
    },
    "Right": {
        "leader": RIGHT_FLYWHEEL_MOTOR1,
        "follower": RIGHT_FLYWHEEL_MOTOR2,
        "max_amp": RIGHT_FLYWHEEL_MAX_AMPERAGE,
    },
}


def _get_numeric(df: pd.DataFrame, key: str) -> pd.Series:
    return get_numeric_cached(df, key)


def defineMetrics() -> Dict[str, Callable[[pd.DataFrame], Tuple[int, str]]]:
    metrics = {}
    for side, info in FLYWHEELS.items():
        leader_id = info["leader"]
        follower_id = info["follower"]
        max_amp = info["max_amp"]
        metrics[f"{side} Flywheel Leader Max Current"] = (
            lambda df, d=leader_id, m=max_amp: _max_current(df, d, m)
        )
        metrics[f"{side} Flywheel Leader Avg Current"] = (
            lambda df, d=leader_id: _avg_current(df, d)
        )
        metrics[f"{side} Flywheel Follower Max Current"] = (
            lambda df, d=follower_id, m=max_amp: _max_current(df, d, m)
        )
        metrics[f"{side} Flywheel Max Velocity"] = (
            lambda df, d=leader_id: _max_velocity(df, d)
        )
        metrics[f"{side} Flywheel Leader-Follower Agreement"] = (
            lambda df, l=leader_id, f=follower_id: _follower_agreement(df, l, f)
        )
        metrics[f"{side} Flywheel Velocity Error"] = (
            lambda df, d=leader_id: _velocity_error(df, d)
        )
    return metrics


def _max_current(df: pd.DataFrame, device_id: int, max_amperage: float) -> Tuple[int, str]:
    key = talon_key(device_id, "StatorCurrent")
    data = _get_numeric(df, key)
    if data.empty:
        return missing(df, key)
    if len(data) < 2:
        return -1, "insufficient_data"
    max_val = smoothed_max(data, current_window_s())
    warn_ratio = float(get_threshold("shared.max_current_warning_ratio", 0.75))
    stoplight = high_is_bad(max_val, max_amperage * warn_ratio, max_amperage)
    return stoplight, f"{max_val:.1f} A"


def _avg_current(df: pd.DataFrame, device_id: int) -> Tuple[int, str]:
    curr_key = talon_key(device_id, "StatorCurrent")
    volt_key = talon_key(device_id, "MotorVoltage")
    currents = _get_numeric(df, curr_key)
    voltages = _get_numeric(df, volt_key)
    if currents.empty:
        return missing(df, curr_key)
    if not voltages.empty:
        combined = pd.DataFrame({"curr": currents, "volt": voltages}).interpolate(
            limit_direction="both"
        )
        min_active_voltage = float(get_threshold("shared.motor_active_voltage_abs_min", 0.5))
        combined = combined[combined["volt"].abs() > min_active_voltage]
        if combined.empty:
            return 0, "0.0 A (motor inactive)"
        avg_val = float(combined["curr"].mean())
    else:
        avg_val = float(currents.mean())
    warning = float(get_threshold("flywheel.avg_current.warning", 25.0))
    critical = float(get_threshold("flywheel.avg_current.critical", 40.0))
    stoplight = high_is_bad(avg_val, warning, critical)
    return stoplight, f"{avg_val:.1f} A"


def _max_velocity(df: pd.DataFrame, device_id: int) -> Tuple[int, str]:
    key = talon_key(device_id, "Velocity")
    data = _get_numeric(df, key)
    if data.empty:
        return missing(df, key)
    max_val = float(data.abs().max())
    return 0, f"{max_val:.1f} rot/s"


def _follower_agreement(df: pd.DataFrame, leader_id: int, follower_id: int) -> Tuple[int, str]:
    leader_vel = _get_numeric(df, talon_key(leader_id, "Velocity"))
    follower_vel = _get_numeric(df, talon_key(follower_id, "Velocity"))
    if leader_vel.empty or follower_vel.empty:
        return missing(df, talon_key(leader_id, "Velocity"), talon_key(follower_id, "Velocity"))
    combined = pd.DataFrame({"leader": leader_vel, "follower": follower_vel}).interpolate(
        limit_direction="both"
    ).dropna()
    if len(combined) < 10:
        return -1, "insufficient_data"
    moving = combined[combined["leader"].abs() > 0.5]
    if moving.empty:
        return 0, "no movement detected"
    corr = float(moving["leader"].corr(moving["follower"]))
    if np.isnan(corr):
        return 0, "no meaningful motion"
    # Follower is opposed, so expect negative correlation
    warning = float(get_threshold("flywheel.follower_agreement_abs_corr.warning", 0.8))
    critical = float(get_threshold("flywheel.follower_agreement_abs_corr.critical", 0.5))
    stoplight = 2 if abs(corr) < critical else (1 if abs(corr) < warning else 0)
    return stoplight, f"r={corr:.3f} (opposed)"


def _velocity_error(df: pd.DataFrame, device_id: int) -> Tuple[int, str]:
    """Mean |ClosedLoopError| when the flywheel is actively spinning."""
    err = _get_numeric(df, talon_key(device_id, "ClosedLoopError"))
    ref = _get_numeric(df, talon_key(device_id, "ClosedLoopReference"))
    if err.empty or ref.empty:
        return missing(df, talon_key(device_id, "ClosedLoopError"), talon_key(device_id, "ClosedLoopReference"), note="needs a Pro-licensed log")
    combined = pd.DataFrame({"err": err, "ref": ref}).interpolate(limit_direction="both").dropna()
    active_ref_min = float(get_threshold("shared.active_ref_abs_min", 1.0))
    active = combined[combined["ref"].abs() > active_ref_min]
    if len(active) < 10:
        return 0, "no active spinning detected"
    mean_err = float(active["err"].abs().mean())
    peak_err = float(active["err"].abs().max())
    warning = float(get_threshold("flywheel.velocity_error.warning", 2.0))
    critical = float(get_threshold("flywheel.velocity_error.critical", 5.0))
    stoplight = high_is_bad(mean_err, warning, critical)
    return stoplight, f"avg {mean_err:.2f} rot/s, peak {peak_err:.1f} rot/s"
