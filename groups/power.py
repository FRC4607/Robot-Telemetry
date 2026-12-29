"""
Power / supply voltage metrics for FRC 4607, 2026 (second robot).
Uses SupplyVoltage and SupplyCurrent from every motor controller in the
device manifest.

Bus voltage is the median of all motor controllers' SupplyVoltage on a common
time grid, not the first controller that happens to have data, so one device
with a bad connection does not stand in for the battery.  Low-voltage time is
measured while the robot is enabled (from RobotEnable) when the log has that
signal.
"""

from typing import Callable, Dict, Tuple
import pandas as pd
import numpy as np
import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from config.device_map import MOTOR_DEVICES
from config.metric_thresholds import get_threshold, high_is_bad, low_is_bad
from analysis import detectors
from analysis import signals as sg
from analysis.common import edge_window_s, voltage_window_s

pd.options.mode.chained_assignment = None


def defineMetrics() -> Dict[str, Callable[[pd.DataFrame], Tuple[int, str]]]:
    return {
        "Bus Starting Voltage": ProcessStartingVoltage,
        "Bus Ending Voltage": ProcessEndingVoltage,
        "Bus Min Voltage": ProcessMinVoltage,
        "Bus Max Total Supply Current": ProcessMaxTotalCurrent,
        "Bus Low Voltage Time": ProcessLowVoltageTime,
        "Bus Voltage Dips": ProcessVoltageDips,
    }


def defineEvents() -> Callable[[pd.DataFrame], list]:
    return detectors.low_voltage_events


def _no_bus_data(df: pd.DataFrame) -> Tuple[int, str]:
    """No motor controller logged SupplyVoltage: every expected one is missing or silent."""
    present = [d for d in MOTOR_DEVICES if detectors._resolve_prefix(df, d) is not None]
    if not present:
        return 2, "no data: no motor controller in log"
    return -1, "signal not in log: SupplyVoltage"


def _bus_voltage(df: pd.DataFrame) -> pd.Series:
    bus = detectors.bus_frame(df)
    if bus is None:
        return pd.Series(dtype=float)
    return bus["voltage"].dropna()


def ProcessStartingVoltage(df: pd.DataFrame) -> Tuple[int, str]:
    data = _bus_voltage(df)
    if data.empty:
        return _no_bus_data(df)
    start_v = sg.edge_mean(data, edge_window_s())
    warning = float(get_threshold("power.starting_voltage.warning", 12.15))
    critical = float(get_threshold("power.starting_voltage.critical", 12.0))
    stoplight = low_is_bad(start_v, warning, critical)
    return stoplight, f"{start_v:.2f} V"


def ProcessEndingVoltage(df: pd.DataFrame) -> Tuple[int, str]:
    data = _bus_voltage(df)
    if data.empty:
        return _no_bus_data(df)
    end_v = sg.edge_mean(data, edge_window_s(), at_end=True)
    warning = float(get_threshold("power.ending_voltage.warning", 10.0))
    critical = float(get_threshold("power.ending_voltage.critical", 9.0))
    stoplight = low_is_bad(end_v, warning, critical)
    return stoplight, f"{end_v:.2f} V"


def ProcessMinVoltage(df: pd.DataFrame) -> Tuple[int, str]:
    data = _bus_voltage(df)
    if data.empty:
        return _no_bus_data(df)
    if len(data) < 2:
        return -1, "insufficient_data"
    min_v = sg.smoothed_min(data, voltage_window_s())
    warning = float(get_threshold("power.min_voltage.warning", 8.0))
    critical = float(get_threshold("power.min_voltage.critical", 7.0))
    stoplight = low_is_bad(min_v, warning, critical)
    return stoplight, f"{min_v:.2f} V"


def ProcessMaxTotalCurrent(df: pd.DataFrame) -> Tuple[int, str]:
    """Sum of SupplyCurrent across all motor controllers, report the smoothed max."""
    bus = detectors.bus_frame(df)
    if bus is None:
        return _no_bus_data(df)
    total = bus["current"].dropna()
    if total.empty:
        return -1, "signal not in log: SupplyCurrent"
    if len(total) < 2:
        return -1, "insufficient_data"
    max_val = sg.smoothed_max(total, float(get_threshold("shared.current_window_s", 0.2)))

    warning = float(get_threshold("power.max_total_current.warning", 200.0))
    critical = float(get_threshold("power.max_total_current.critical", 250.0))
    stoplight = high_is_bad(max_val, warning, critical)
    return stoplight, f"{max_val:.1f} A"


def ProcessLowVoltageTime(df: pd.DataFrame) -> Tuple[int, str]:
    """Enabled seconds with the bus below the low-voltage warning level."""
    if detectors.bus_frame(df) is None:
        return _no_bus_data(df)
    warn_v = float(get_threshold("power.low_voltage.warning_v", 8.0))
    dips = detectors.low_voltage_events(df)
    seconds = sum(e.duration_s for e in dips)
    warning = float(get_threshold("power.seconds_below_warning.warning", 0.5))
    critical = float(get_threshold("power.seconds_below_warning.critical", 3.0))
    stoplight = high_is_bad(seconds, warning, critical)
    scope = "enabled" if sg.enabled_windows(df) is not None else "whole log, enable state unknown"
    return stoplight, f"{seconds:.2f} s below {warn_v:.1f} V ({scope})"


def ProcessVoltageDips(df: pd.DataFrame) -> Tuple[int, str]:
    """Count of separate low-voltage dips; critical when any dip held below the critical level."""
    if detectors.bus_frame(df) is None:
        return _no_bus_data(df)
    dips = detectors.low_voltage_events(df)
    if not dips:
        return 0, "0 dips"
    worst = max(dips, key=lambda e: (e.severity, e.duration_s))
    stoplight = max(e.severity for e in dips)
    return stoplight, f"{len(dips)} dip(s); worst: {worst.detail}"
