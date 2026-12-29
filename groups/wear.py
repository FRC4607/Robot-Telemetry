"""
Wear / trend features for FRC 4607, 2026 (second robot).

These metrics are numbers to follow from match to match, not pass/fail
checks: each returns severity 0 with a numeric value (stored in
metrics.value_num), and trend_report.py compares the newest log with the
history.  No absolute thresholds are set here because none have been
validated on real logs yet.

  Battery Internal Resistance   slope of bus voltage against total supply current
  Battery Open-Circuit Voltage  the same fit's zero-current intercept
  <device> Branch Resistance    extra voltage drop of one controller per amp it
                                draws, relative to the bus median: connector,
                                crimp, breaker or wire to that device
  <module> Drive Current per Speed   stator amps per rot/s at steady speed:
                                gearbox, bearing or tread drag in one module
  Drive Current Spread          worst module / median module, comparable from
                                the first log
  Gyro Bias Disabled            mean yaw rate while disabled and still
"""

from typing import Callable, Dict, Optional, Tuple
import pandas as pd
import numpy as np
import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from config.device_map import MOTOR_DEVICES, SWERVE_MODULES, pigeon_key, talon_key
from config.metric_thresholds import get_threshold
from analysis import detectors
from analysis import signals as sg
from analysis.common import missing
from metric_cache import get_derived_cached, get_numeric_cached

pd.options.mode.chained_assignment = None

Result = Tuple[int, str, Optional[float], Optional[str]]


def defineMetrics() -> Dict[str, Callable[[pd.DataFrame], tuple]]:
    metrics: Dict[str, Callable[[pd.DataFrame], tuple]] = {
        "Battery Internal Resistance": _battery_resistance,
        "Battery Open-Circuit Voltage": _battery_ocv,
    }
    for dev in MOTOR_DEVICES:
        metrics[f"{dev.name} Branch Resistance"] = lambda df, d=dev: _branch_resistance(df, d)
    for name, ids in SWERVE_MODULES.items():
        abbrev = "".join(w[0] for w in name.split())
        metrics[f"{abbrev} Drive Current per Speed"] = lambda df, d=ids["drive"]: _drive_current_per_speed(df, d)
    metrics["Drive Current Spread"] = _drive_current_spread
    metrics["Gyro Bias Disabled"] = _gyro_bias_disabled
    return metrics


def _min_samples() -> int:
    return int(get_threshold("wear.min_samples", 50))


def _fit(x: np.ndarray, y: np.ndarray) -> Optional[Tuple[float, float]]:
    """Least-squares slope and intercept, or None when x has too little spread."""
    ok = np.isfinite(x) & np.isfinite(y)
    x, y = x[ok], y[ok]
    if len(x) < _min_samples():
        return None
    min_range = float(get_threshold("wear.min_current_range_a", 20.0))
    if float(np.percentile(x, 98) - np.percentile(x, 2)) < min_range:
        return None
    slope, intercept = np.polyfit(x, y, 1)
    return float(slope), float(intercept)


# ── Battery ──────────────────────────────────────────────────────────────────
def _battery_fit(df: pd.DataFrame):
    def build(df_):
        bus = detectors.bus_frame(df_)
        if bus is None:
            return None
        mask = sg.mask_in_windows(bus.index.to_numpy(), sg.enabled_windows(df_))
        return _fit(bus["current"].to_numpy()[mask], bus["voltage"].to_numpy()[mask])
    return get_derived_cached(df, "wear:battery_fit", build)


def _battery_resistance(df: pd.DataFrame) -> tuple:
    if detectors.bus_frame(df) is None:
        return -1, "signal not in log: SupplyVoltage"
    fit = _battery_fit(df)
    if fit is None:
        return -1, "insufficient_data (not enough current variation while enabled)"
    milliohm = -fit[0] * 1000.0
    return 0, f"{milliohm:.1f} mOhm", milliohm, "mOhm"


def _battery_ocv(df: pd.DataFrame) -> tuple:
    if detectors.bus_frame(df) is None:
        return -1, "signal not in log: SupplyVoltage"
    fit = _battery_fit(df)
    if fit is None:
        return -1, "insufficient_data (not enough current variation while enabled)"
    return 0, f"{fit[1]:.2f} V", fit[1], "V"


# ── Per-device branch ────────────────────────────────────────────────────────
def _branch_resistance(df: pd.DataFrame, dev) -> tuple:
    prefix = detectors._resolve_prefix(df, dev)
    if prefix is None:
        return 2, f"no data: {dev.label} absent from log"
    voltage = get_numeric_cached(df, prefix + "SupplyVoltage")
    current = get_numeric_cached(df, prefix + "SupplyCurrent")
    if voltage.empty or current.empty:
        return missing(df, prefix + "SupplyVoltage", prefix + "SupplyCurrent")
    bus = detectors.bus_frame(df)
    grid = bus.index.to_numpy()
    mask = sg.mask_in_windows(grid, sg.enabled_windows(df))
    max_gap = float(get_threshold("power.resample_max_gap_s", 1.0))
    v = sg.resample(voltage, grid, max_gap)[mask]
    i = sg.resample(current, grid, max_gap)[mask]
    drop = bus["voltage"].to_numpy()[mask] - v          # positive when this device sees less than the bus
    ok = np.isfinite(i) & np.isfinite(drop)
    if int(ok.sum()) < _min_samples():
        return -1, "insufficient_data"
    min_range = float(get_threshold("wear.min_branch_current_range_a", 5.0))
    if float(np.percentile(i[ok], 98) - np.percentile(i[ok], 2)) < min_range:
        return -1, "insufficient_data (device current barely changed)"
    slope = float(np.polyfit(i[ok], drop[ok], 1)[0])
    milliohm = slope * 1000.0
    return 0, f"{milliohm:.1f} mOhm relative to bus", milliohm, "mOhm"


# ── Swerve drive drag ────────────────────────────────────────────────────────
def _drive_ratio(df: pd.DataFrame, drive_id: int) -> Optional[float]:
    def build(df_):
        vel = get_numeric_cached(df_, talon_key(drive_id, "Velocity"))
        cur = get_numeric_cached(df_, talon_key(drive_id, "StatorCurrent"))
        if len(vel) < _min_samples() or cur.empty:
            return None
        ts = vel.index.to_numpy().astype(np.int64)
        speed = np.abs(vel.to_numpy())
        current = np.abs(sg.resample(cur, ts, 1.0))
        dt = np.gradient(ts / 1e6)
        with np.errstate(divide="ignore", invalid="ignore"):
            accel = np.abs(np.gradient(vel.to_numpy()) / dt)
        top = float(np.percentile(speed, 95))
        if top <= 0:
            return None
        min_fraction = float(get_threshold("wear.cruise_min_speed_fraction", 0.25))
        max_accel = float(get_threshold("wear.cruise_max_accel_rps2", 5.0))
        steady = (
            (speed > min_fraction * top) & (accel < max_accel) & np.isfinite(current)
            & sg.mask_in_windows(ts, sg.enabled_windows(df_))
        )
        if int(steady.sum()) < _min_samples():
            return None
        return float(np.mean(current[steady]) / np.mean(speed[steady]))
    return get_derived_cached(df, f"wear:drive_ratio:{drive_id}", build)


def _drive_current_per_speed(df: pd.DataFrame, drive_id: int) -> tuple:
    key = talon_key(drive_id, "Velocity")
    if get_numeric_cached(df, key).empty:
        return missing(df, key)
    ratio = _drive_ratio(df, drive_id)
    if ratio is None:
        return -1, "insufficient_data (not enough steady driving)"
    return 0, f"{ratio:.3f} A per rot/s", ratio, "A/(rot/s)"


def _drive_current_spread(df: pd.DataFrame) -> tuple:
    ratios = {}
    for name, ids in SWERVE_MODULES.items():
        r = _drive_ratio(df, ids["drive"])
        if r is not None:
            ratios["".join(w[0] for w in name.split())] = r
    if len(ratios) < 3:
        return -1, "insufficient_data (fewer than 3 modules with steady driving)"
    median = float(np.median(list(ratios.values())))
    if median <= 0:
        return -1, "insufficient_data"
    worst = max(ratios, key=lambda k: ratios[k])
    spread = ratios[worst] / median
    return 0, f"{spread:.2f} x median (highest: {worst})", spread, "ratio"


# ── Gyro ─────────────────────────────────────────────────────────────────────
def _gyro_bias_disabled(df: pd.DataFrame) -> tuple:
    key = pigeon_key("AngularVelocityZWorld")
    rate = get_numeric_cached(df, key)
    if rate.empty:
        return missing(df, key)
    enabled = sg.enabled_windows(df)
    if enabled is None:
        return -1, "signal not in log: RobotEnable"
    ts = rate.index.to_numpy()
    disabled = ~sg.mask_in_windows(ts, enabled)
    still = disabled & (np.abs(rate.to_numpy()) < float(get_threshold("wear.gyro_still_max_dps", 2.0)))
    if int(still.sum()) < _min_samples():
        return -1, "insufficient_data (not enough disabled, still samples)"
    bias = float(rate.to_numpy()[still].mean())
    return 0, f"{bias:.4f} deg/s", bias, "deg/s"
