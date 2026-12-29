"""
Device Fault metrics for FRC 4607, 2026 (second robot).

Reads every Phoenix6 Fault_* and StickyFault_* flag present in the log, on
every device type (TalonFX, TalonFXS, CANcoder, Pigeon 2), and judges them by
events (the flag becoming set), not by the percentage of samples in which it
was set.  Fault frames arrive at about 4 Hz, so a 200 ms brownout is one
sample: a percentage hides it, an event does not.

Severity per flag comes from faults.flag_severity in
config/metric_thresholds.json.
"""

from typing import Callable, Dict, Iterable, List, Tuple
import pandas as pd
import numpy as np
import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from config.metric_thresholds import get_threshold, high_is_bad, low_is_bad
from analysis import detectors
from analysis import signals as sg
from analysis.detectors import Event
from metric_cache import get_keys_cached

pd.options.mode.chained_assignment = None

_BROWNOUT = ("BridgeBrownout",)
_UNDERVOLTAGE = ("Undervoltage", "UnstableSupplyV")
_BOOT = ("BootDuringEnable",)
_HARDWARE = ("Hardware", "BridgeShort")
_OVERTEMP = ("DeviceTemp", "ProcTemp", "MotorTempSensorTooHot")
_FEEDBACK = (
    "RemoteSensorDataInvalid", "RemoteSensorReset", "RemoteSensorPosOverflow",
    "FusedSensorOutOfSync", "BadMagnet", "HallSensorMissing", "DriveDisabledHallSensor",
    "MotorTempSensorMissing",
)
_NAMED = set(_BROWNOUT + _UNDERVOLTAGE + _BOOT + _HARDWARE + _OVERTEMP + _FEEDBACK)


def defineMetrics() -> Dict[str, Callable[[pd.DataFrame], Tuple[int, str]]]:
    return {
        "Log Duration": _log_duration_health,
        "Enabled Time": _enabled_time,
        "Log End State": _log_end_state,
        "Brownout Count": _brownout_count,
        "Brownout Devices": _brownout_devices,
        "Undervoltage Faults": lambda df: _flag_metric(df, _UNDERVOLTAGE),
        "Device Restarts": _device_restarts,
        "Hardware Faults": lambda df: _flag_metric(df, _HARDWARE),
        "Overtemp Faults": lambda df: _flag_metric(df, _OVERTEMP),
        "Remote Sensor Faults": lambda df: _flag_metric(df, _FEEDBACK),
        "Stall / Feedback Loss": _stalls,
        "Setpoint Sanity": _setpoints,
        "Other Faults": _other_faults,
    }


def defineEvents() -> Callable[[pd.DataFrame], List[Event]]:
    def _events(df: pd.DataFrame) -> List[Event]:
        return (
            detectors.fault_flag_events(df) + detectors.reboot_events(df)
            + detectors.stall_events(df) + detectors.setpoint_events(df)
            + detectors.enable_events(df)
        )
    return _events


# ── Helpers ───────────────────────────────────────────────────────────────────
def _flag_of(event: Event) -> str:
    return event.type.split(":", 1)[1] if ":" in event.type else ""


def _flag_events(df: pd.DataFrame, flags: Iterable[str]) -> List[Event]:
    wanted = set(flags)
    return [
        e for e in detectors.fault_flag_events(df)
        if e.type.startswith(("fault:", "sticky:")) and _flag_of(e) in wanted
    ]


def _has_flag_keys(df: pd.DataFrame, flags: Iterable[str]) -> bool:
    """True when the log carries at least one of these fault signals."""
    suffixes = tuple(f"/Fault_{f}" for f in flags) + tuple(f"/StickyFault_{f}" for f in flags)
    return any(str(k).endswith(suffixes) for k in get_keys_cached(df))


def _summarise(events: List[Event], limit: int = 6) -> str:
    """"FL Drive BridgeBrownout x2 (first t=41.2s), ..." grouped per device and flag."""
    groups: Dict[Tuple[str, str], List[Event]] = {}
    for e in events:
        groups.setdefault((e.name, _flag_of(e) or e.type), []).append(e)
    parts = []
    for (name, flag), evs in sorted(groups.items(), key=lambda kv: min(e.start_us for e in kv[1])):
        first = min(e.start_us for e in evs)
        count = f" x{len(evs)}" if len(evs) > 1 else ""
        parts.append(f"{name} {flag}{count} (first {sg.fmt_time(first)})")
    text = ", ".join(parts[:limit])
    if len(parts) > limit:
        text += f", +{len(parts) - limit} more"
    return text


def _flag_metric(df: pd.DataFrame, flags: Tuple[str, ...]) -> Tuple[int, str]:
    events = _flag_events(df, flags)
    if not events:
        if not _has_flag_keys(df, flags):
            return -1, "signal not in log: " + "/".join(f"Fault_{f}" for f in flags)
        return 0, "none"
    return max(e.severity for e in events), _summarise(events)


# ── Log duration / enable state ───────────────────────────────────────────────
def _log_duration_seconds(df: pd.DataFrame) -> float | None:
    """Compute captured duration from wpilog timestamps (microseconds)."""
    if df.empty or len(df.index) < 2:
        return None
    try:
        start_us = int(df.index.min())
        end_us = int(df.index.max())
    except (TypeError, ValueError):
        return None
    if end_us <= start_us:
        return 0.0
    return (end_us - start_us) / 1_000_000.0


def _is_on_field(df: pd.DataFrame) -> bool:
    return any(str(k).startswith("FMS/") for k in get_keys_cached(df))


def _log_duration_health(df: pd.DataFrame) -> Tuple[int, str]:
    """Flag suspiciously short logs that often indicate reboot/restart or partial capture.

    Skipped for off-field logs (no FMS data) since short pit/practice runs are expected.
    The robot code writes FMS/* only in teleopInit, so a match log that ends
    during auto is also treated as off-field here; "Enabled Time" and
    "Log End State" cover that case.
    """
    if not _is_on_field(df):
        return 0, "off-field (skipped)"

    duration_s = _log_duration_seconds(df)
    if duration_s is None:
        return -1, "insufficient_data"

    warning = float(get_threshold("faults.log_duration_s.warning", 140.0))
    critical = float(get_threshold("faults.log_duration_s.critical", 110.0))
    stoplight = low_is_bad(duration_s, warning, critical)

    if stoplight == 0:
        return 0, f"{duration_s:.1f}s captured"
    if stoplight == 1:
        return 1, f"{duration_s:.1f}s captured (short log)"
    return 2, f"{duration_s:.1f}s captured (possible restart/partial)"


def _enabled_time(df: pd.DataFrame) -> Tuple[int, str]:
    """Enabled seconds from RobotEnable.  Judged against the match length only for on-field logs."""
    seconds = detectors.enabled_seconds(df)
    if seconds is None:
        return -1, "signal not in log: RobotEnable"
    periods = len(sg.enabled_windows(df) or [])
    text = f"{seconds:.1f} s enabled in {periods} period(s)"
    if not _is_on_field(df):
        return 0, text + " (off-field)"
    warning = float(get_threshold("faults.enabled_time_s.warning", 140.0))
    critical = float(get_threshold("faults.enabled_time_s.critical", 110.0))
    return low_is_bad(seconds, warning, critical), text


def _log_end_state(df: pd.DataFrame) -> Tuple[int, str]:
    """A log that stops while the robot is enabled ended abnormally."""
    if detectors.enabled_seconds(df) is None:
        return -1, "signal not in log: RobotEnable"
    ended = [e for e in detectors.enable_events(df) if e.type == "ended_while_enabled"]
    if ended:
        return ended[0].severity, ended[0].detail
    return 0, "ended disabled"


# ── Fault flags ───────────────────────────────────────────────────────────────
def _brownout_count(df: pd.DataFrame) -> Tuple[int, str]:
    """Total bridge brownout events across all devices."""
    events = _flag_events(df, _BROWNOUT)
    if not events:
        if not _has_flag_keys(df, _BROWNOUT):
            return -1, "signal not in log: Fault_BridgeBrownout"
        return 0, "0 brownouts"
    warning = float(get_threshold("faults.brownout_events.warning", 0))
    critical = float(get_threshold("faults.brownout_events.critical", 0))
    stoplight = high_is_bad(float(len(events)), warning, critical)
    devices = {e.device for e in events}
    first = min(e.start_us for e in events)
    return stoplight, f"{len(events)} event(s) on {len(devices)} device(s), first {sg.fmt_time(first)}"


def _brownout_devices(df: pd.DataFrame) -> Tuple[int, str]:
    """List which devices experienced brownouts."""
    events = _flag_events(df, _BROWNOUT)
    if not events:
        if not _has_flag_keys(df, _BROWNOUT):
            return -1, "signal not in log: Fault_BridgeBrownout"
        return 0, "none"
    names = sorted({e.name for e in events})
    warning = float(get_threshold("faults.brownout_devices_count.warning", 0))
    critical = float(get_threshold("faults.brownout_devices_count.critical", 0))
    stoplight = high_is_bad(float(len(names)), warning, critical)
    return stoplight, ", ".join(names)


def _device_restarts(df: pd.DataFrame) -> Tuple[int, str]:
    """Devices that restarted during the log: BootDuringEnable flags and UpTime resets."""
    flag_events = _flag_events(df, _BOOT)
    reboots = detectors.reboot_events(df)
    upstream = [e for e in reboots if e.type == "power_loss_upstream"]
    single = [e for e in reboots if e.type == "reboot"]
    if not flag_events and not reboots:
        has_uptime = any(str(k).endswith("/UpTime") for k in get_keys_cached(df))
        if not _has_flag_keys(df, _BOOT) and not has_uptime:
            return -1, "signal not in log: Fault_BootDuringEnable"
        return 0, "none"
    if upstream:
        return 2, "; ".join(e.detail for e in upstream[:2])
    names = sorted({e.name for e in flag_events + single})
    first = min(e.start_us for e in flag_events + single)
    return 2, f"{', '.join(names)} restarted (first {sg.fmt_time(first)})"


def _other_faults(df: pd.DataFrame) -> Tuple[int, str]:
    """Any fault flag not covered by a named metric above, at its configured severity."""
    events = [
        e for e in detectors.fault_flag_events(df)
        if e.type.startswith(("fault:", "sticky:")) and _flag_of(e) not in _NAMED
    ]
    if not events:
        return 0, "none"
    return max(e.severity for e in events), _summarise(events)


# ── Inferred faults ───────────────────────────────────────────────────────────
def _stalls(df: pd.DataFrame) -> Tuple[int, str]:
    events = detectors.stall_events(df)
    if not events:
        return 0, "none"
    worst = max(events, key=lambda e: e.duration_s)
    names = sorted({e.name for e in events})
    return max(e.severity for e in events), f"{', '.join(names)}; longest: {worst.name} {worst.detail}"


def _setpoints(df: pd.DataFrame) -> Tuple[int, str]:
    events = detectors.setpoint_events(df)
    if not events:
        return 0, "none"
    worst = max(events, key=lambda e: (e.severity, e.duration_s))
    return max(e.severity for e in events), f"{len(events)} event(s); worst: {worst.name} {worst.detail}"
