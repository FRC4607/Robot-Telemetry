"""
Hood metrics for FRC 4607, 2026 (second robot).
Left Hood: TalonFXS ID 8, Right Hood: TalonFXS ID 9.
kMaxAmperage=80.

The hoods are TalonFXS controllers.  Keys are resolved against the log
(Phoenix6/TalonFXS-8/... first, Phoenix6/TalonFX-8/... as a fallback), because
the prefix owlet writes for a TalonFXS has not been confirmed on a real log.
"""

from typing import Callable, Dict, Tuple
import pandas as pd
import numpy as np
import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from config.device_map import (
    LEFT_HOOD_MOTOR, LEFT_HOOD_MAX_AMPERAGE,
    RIGHT_HOOD_MOTOR, RIGHT_HOOD_MAX_AMPERAGE,
    talon_key,
)
from config.metric_thresholds import get_threshold, high_is_bad
from metric_cache import get_numeric_cached
from analysis.common import current_window_s, missing, motor_key, voltage_window_s
from analysis.signals import smoothed_max, smoothed_min

pd.options.mode.chained_assignment = None

HOODS = {
    "Left": (LEFT_HOOD_MOTOR, LEFT_HOOD_MAX_AMPERAGE),
    "Right": (RIGHT_HOOD_MOTOR, RIGHT_HOOD_MAX_AMPERAGE),
}


def _get_numeric(df: pd.DataFrame, key: str) -> pd.Series:
    return get_numeric_cached(df, key)


def defineMetrics() -> Dict[str, Callable[[pd.DataFrame], Tuple[int, str]]]:
    metrics = {}
    for side, (motor_id, max_amp) in HOODS.items():
        metrics[f"{side} Hood Max Current"] = (
            lambda df, d=motor_id, m=max_amp: _max_current(df, d, m)
        )
        metrics[f"{side} Hood Avg Current"] = (
            lambda df, d=motor_id: _avg_current(df, d)
        )
        metrics[f"{side} Hood Position Range"] = (
            lambda df, d=motor_id: _position_range(df, d)
        )
        metrics[f"{side} Hood Position Error"] = (
            lambda df, d=motor_id: _position_error(df, d)
        )
    return metrics


def _max_current(df: pd.DataFrame, device_id: int, max_amperage: float) -> Tuple[int, str]:
    key = motor_key(df, device_id, "StatorCurrent")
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
    curr_key = motor_key(df, device_id, "StatorCurrent")
    volt_key = motor_key(df, device_id, "MotorVoltage")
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
    warning = float(get_threshold("hood.avg_current.warning", 18.0))
    critical = float(get_threshold("hood.avg_current.critical", 30.0))
    stoplight = high_is_bad(avg_val, warning, critical)
    return stoplight, f"{avg_val:.1f} A"


def _position_range(df: pd.DataFrame, device_id: int) -> Tuple[int, str]:
    key = motor_key(df, device_id, "Position")
    data = _get_numeric(df, key)
    if data.empty:
        return missing(df, key)
    min_pos = float(data.min())
    max_pos = float(data.max())
    return 0, f"{min_pos:.2f} to {max_pos:.2f} rot"


def _position_error(df: pd.DataFrame, device_id: int) -> Tuple[int, str]:
    """Mean |ClosedLoopError| when the hood is actively positioning."""
    err = _get_numeric(df, motor_key(df, device_id, "ClosedLoopError"))
    ref = _get_numeric(df, motor_key(df, device_id, "ClosedLoopReference"))
    if err.empty or ref.empty:
        return missing(df, motor_key(df, device_id, "ClosedLoopError"), motor_key(df, device_id, "ClosedLoopReference"), note="needs a Pro-licensed log")
    combined = pd.DataFrame({"err": err, "ref": ref}).interpolate(limit_direction="both").dropna()
    ref_diff = combined["ref"].diff().abs()
    active = combined[ref_diff > 0.0001]
    if len(active) < 10:
        active = combined[combined["err"].abs() > 0.0001]
    if len(active) < 10:
        return 0, "no active positioning detected"
    mean_err = float(active["err"].abs().mean())
    peak_err = float(active["err"].abs().max())
    mean_deg = mean_err * 360.0
    peak_deg = peak_err * 360.0
    warning = float(get_threshold("hood.position_error_deg.warning", 2.0))
    critical = float(get_threshold("hood.position_error_deg.critical", 5.0))
    stoplight = high_is_bad(mean_deg, warning, critical)
    return stoplight, f"avg {mean_deg:.2f} deg, peak {peak_deg:.1f} deg"
