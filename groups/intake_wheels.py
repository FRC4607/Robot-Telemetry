"""
Intake Wheels metrics for FRC 4607, 2026 (second robot).
TalonFX ID 14, VelocityTorqueCurrentFOC, kMaxAmperage=80.
"""

from typing import Callable, Dict, Tuple
import pandas as pd
import numpy as np
import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from config.device_map import INTAKE_WHEELS_MOTOR, INTAKE_WHEELS_MAX_AMPERAGE, talon_key
from config.metric_thresholds import get_threshold, high_is_bad
from metric_cache import get_numeric_cached
from analysis.common import current_window_s, missing, voltage_window_s
from analysis.signals import smoothed_max, smoothed_min

pd.options.mode.chained_assignment = None

MOTOR_ID = INTAKE_WHEELS_MOTOR


def _get_numeric(df: pd.DataFrame, key: str) -> pd.Series:
    return get_numeric_cached(df, key)


def defineMetrics() -> Dict[str, Callable[[pd.DataFrame], Tuple[int, str]]]:
    return {
        "Intake Wheels Max Current": ProcessMaxCurrent,
        "Intake Wheels Avg Current": ProcessAvgCurrent,
        "Intake Wheels Max Velocity": ProcessMaxVelocity,
        "Intake Wheels Velocity Error": ProcessVelocityError,
    }


def ProcessMaxCurrent(df: pd.DataFrame) -> Tuple[int, str]:
    key = talon_key(MOTOR_ID, "StatorCurrent")
    data = _get_numeric(df, key)
    if data.empty:
        return missing(df, key)
    if len(data) < 2:
        return -1, "insufficient_data"
    max_val = smoothed_max(data, current_window_s())
    warn_ratio = float(get_threshold("shared.max_current_warning_ratio", 0.75))
    stoplight = high_is_bad(max_val, INTAKE_WHEELS_MAX_AMPERAGE * warn_ratio, INTAKE_WHEELS_MAX_AMPERAGE)
    return stoplight, f"{max_val:.1f} A"


def ProcessAvgCurrent(df: pd.DataFrame) -> Tuple[int, str]:
    curr_key = talon_key(MOTOR_ID, "StatorCurrent")
    volt_key = talon_key(MOTOR_ID, "MotorVoltage")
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
    warning = float(get_threshold("intake_wheels.avg_current.warning", 22.0))
    critical = float(get_threshold("intake_wheels.avg_current.critical", 30.0))
    stoplight = high_is_bad(avg_val, warning, critical)
    return stoplight, f"{avg_val:.1f} A"


def ProcessMaxVelocity(df: pd.DataFrame) -> Tuple[int, str]:
    key = talon_key(MOTOR_ID, "Velocity")
    data = _get_numeric(df, key)
    if data.empty:
        return missing(df, key)
    max_val = float(data.abs().max())
    return 0, f"{max_val:.1f} rot/s"


def ProcessVelocityError(df: pd.DataFrame) -> Tuple[int, str]:
    """Mean |ClosedLoopError| when the intake wheels are actively spinning."""
    err = _get_numeric(df, talon_key(MOTOR_ID, "ClosedLoopError"))
    ref = _get_numeric(df, talon_key(MOTOR_ID, "ClosedLoopReference"))
    if err.empty or ref.empty:
        return missing(df, talon_key(MOTOR_ID, "ClosedLoopError"), talon_key(MOTOR_ID, "ClosedLoopReference"), note="needs a Pro-licensed log")
    combined = pd.DataFrame({"err": err, "ref": ref}).interpolate(limit_direction="both").dropna()
    active = combined[combined["ref"].abs() > 1.0]
    if len(active) < 10:
        return 0, "no active spinning detected"
    mean_err = float(active["err"].abs().mean())
    peak_err = float(active["err"].abs().max())
    warning = float(get_threshold("intake_wheels.velocity_error.warning", 2.0))
    critical = float(get_threshold("intake_wheels.velocity_error.critical", 5.0))
    stoplight = high_is_bad(mean_err, warning, critical)
    return stoplight, f"avg {mean_err:.2f} rot/s, peak {peak_err:.1f} rot/s"
