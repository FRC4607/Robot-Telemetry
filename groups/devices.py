"""
Device presence and CAN health for FRC 4607, 2026 (second robot).

Uses the device manifest in config/device_map.py.  A device the robot should
have that never appears in the log is a fault, not "no data".  Silences in a
device's frames are reported as frame gaps, and a silence shared by most
devices as a bus dropout.

Checked on synthetic logs only.  The gap thresholds in
config/metric_thresholds.json (devices.*) assume hoot logs record every
received status frame; confirm on a real log before relying on the yellow
level.
"""

from typing import Callable, Dict, List, Tuple
import pandas as pd
import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from config.device_map import EXPECTED_DEVICES
from config.metric_thresholds import get_threshold, high_is_bad
from analysis import detectors
from analysis import signals as sg
from analysis.detectors import Event

pd.options.mode.chained_assignment = None


def defineMetrics() -> Dict[str, Callable[[pd.DataFrame], Tuple[int, str]]]:
    return {
        "Missing Devices": _missing_devices,
        "Device Frame Gaps": _frame_gaps,
        "Bus Dropouts": _bus_dropouts,
        "Frame Gaps per Enabled Minute": _gap_rate,
    }


def defineEvents() -> Callable[[pd.DataFrame], List[Event]]:
    return detectors.frame_gap_events


def _missing_devices(df: pd.DataFrame) -> Tuple[int, str]:
    missing = detectors.missing_devices(df)
    total = len(EXPECTED_DEVICES)
    if not missing:
        return 0, f"all {total} expected devices present"
    names = ", ".join(d.label for d in missing[:8])
    if len(missing) > 8:
        names += f", +{len(missing) - 8} more"
    return 2, f"{len(missing)} of {total} missing: {names}"


def _gaps(df: pd.DataFrame) -> List[Event]:
    return [e for e in detectors.frame_gap_events(df) if e.type == "frame_gap"]


def _frame_gaps(df: pd.DataFrame) -> Tuple[int, str]:
    if len(detectors.missing_devices(df)) == len(EXPECTED_DEVICES):
        return 2, "no data: no expected device in log"
    gaps = _gaps(df)
    if not gaps:
        return 0, "none"
    worst = max(gaps, key=lambda e: (e.severity, e.duration_s))
    devices = sorted({e.name for e in gaps})
    return max(e.severity for e in gaps), (
        f"{len(gaps)} gap(s) on {len(devices)} device(s): {', '.join(devices[:6])}"
        + (f", +{len(devices) - 6} more" if len(devices) > 6 else "")
        + f"; worst: {worst.name} {worst.detail}"
    )


def _bus_dropouts(df: pd.DataFrame) -> Tuple[int, str]:
    if len(detectors.missing_devices(df)) == len(EXPECTED_DEVICES):
        return 2, "no data: no expected device in log"
    drops = [e for e in detectors.frame_gap_events(df) if e.type == "bus_dropout"]
    if not drops:
        return 0, "none"
    worst = max(drops, key=lambda e: e.duration_s)
    return max(e.severity for e in drops), f"{len(drops)} dropout(s); longest: {worst.detail}"


def _gap_rate(df: pd.DataFrame) -> Tuple[int, str]:
    """Frame gaps per enabled minute: the trend feature for an intermittent connector."""
    seconds = detectors.enabled_seconds(df)
    if seconds is None:
        return -1, "signal not in log: RobotEnable"
    if seconds < 10.0:
        return -1, "insufficient_data"
    enabled = sg.enabled_windows(df)
    gaps = [e for e in _gaps(df) if sg.in_windows(e.start_us, enabled) or sg.in_windows(e.end_us, enabled)]
    rate = len(gaps) / (seconds / 60.0)
    warning = float(get_threshold("devices.gaps_per_enabled_minute.warning", 1.0))
    critical = float(get_threshold("devices.gaps_per_enabled_minute.critical", 5.0))
    return high_is_bad(rate, warning, critical), f"{rate:.2f} gaps/min"
