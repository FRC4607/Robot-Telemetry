"""Instant-fault detectors.

Each detector reads one parsed log (the long Timestamp/Key/Value DataFrame)
and returns a list of Event objects: what happened, on which device, when,
how bad, and the evidence.  Metric groups summarise events into stoplight
rows; run.py stores the events themselves in the `events` table.

All thresholds come from config/metric_thresholds.json.  They were chosen
from the review and from CTRE documentation, and checked on synthetic logs
only.  Expect to tune them against real match logs.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from analysis import signals as sg
from config.device_map import (
    EXPECTED_DEVICES, MOTOR_DEVICES, SWERVE_SPEED_AT_12V, Device, device_name,
)
from config.metric_thresholds import get_threshold
from metric_cache import (
    device_present, get_array_series_cached, get_derived_cached, get_keys_cached,
    get_numeric_cached, get_raw_cached,
)

US = sg.US

_FAULT_KEY_RE = re.compile(r"^Phoenix6/([^/]+)/(Sticky)?Fault_(\w+)$")
_DEVICE_KEY_RE = re.compile(r"^Phoenix6/([^/]+)/(.+)$")


@dataclass(frozen=True)
class Event:
    """One detected occurrence in a log."""

    type: str          # e.g. "fault:BridgeBrownout", "frame_gap", "low_voltage"
    device: str        # "TalonFX-23", "bus", ...
    start_us: int      # log timestamp, microseconds
    end_us: int
    severity: int      # 1 = warning, 2 = critical, 0 = informational
    detail: str

    @property
    def duration_s(self) -> float:
        return (self.end_us - self.start_us) / US

    @property
    def name(self) -> str:
        return device_name(self.device)

    def as_dict(self) -> dict:
        return asdict(self)


# ── Fault flags ───────────────────────────────────────────────────────────────
def fault_severity(flag: str) -> int:
    """Severity for a Fault_<flag> name, from faults.flag_severity in the thresholds file."""
    table = get_threshold("faults.flag_severity", {}) or {}
    if flag in table:
        return int(table[flag])
    return int(table.get("default", 1))


def _detect_fault_flags(df: pd.DataFrame) -> List[Event]:
    """One event per interval a Fault_* flag is set, on every Phoenix device in the log.

    Reads whatever fault keys the log has, so it covers TalonFX, TalonFXS,
    CANcoder and Pigeon 2 without a per-type list.  Sticky faults produce an
    event only when they become set during the log; a sticky flag that was
    already set at the first sample is history from before this log.

    Flags listed in faults.warning_when_disabled (remote-sensor and supply
    flags that are commonly set while a robot boots or sits disabled) are at
    most a warning when the whole event lies in disabled time.  That needs
    RobotEnable in the log; without it the full severity applies.
    """
    enabled = sg.enabled_windows(df)
    disabled_cap = set(get_threshold("faults.warning_when_disabled", []) or [])
    events: List[Event] = []
    for key in sorted(get_keys_cached(df)):
        m = _FAULT_KEY_RE.match(str(key))
        if not m:
            continue
        device, sticky, flag = m.group(1), bool(m.group(2)), m.group(3)
        series = get_numeric_cached(df, key)
        if series.empty:
            continue
        intervals = sg.active_intervals(series)
        if sticky and intervals and intervals[0][0] == int(series.index[0]):
            intervals = intervals[1:]
        severity = fault_severity(flag)
        capped = flag in disabled_cap
        for start, end in intervals:
            when = ""
            event_severity = severity
            if enabled is not None:
                touches_enabled = bool(sg.clip_intervals([(start, end)], enabled))
                when = " while enabled" if touches_enabled else " while disabled"
                if capped and not touches_enabled:
                    event_severity = min(severity, 1)
            kind = "sticky" if sticky else "fault"
            events.append(Event(
                type=f"{kind}:{flag}", device=device, start_us=start, end_us=end,
                severity=event_severity,
                detail=f"{flag} set at {sg.fmt_time(start)}{when}"
                       + ("" if sticky else f" for {(end - start) / US:.2f}s"),
            ))
    return events


def fault_flag_events(df: pd.DataFrame) -> List[Event]:
    return get_derived_cached(df, "events:fault_flags", _detect_fault_flags)


# ── Reboots / power loss ──────────────────────────────────────────────────────
def _detect_reboots(df: pd.DataFrame) -> List[Event]:
    """Device restarts: an UpTime counter that goes backwards.

    Also groups boot evidence (UpTime resets and BootDuringEnable flags) that
    lands on several devices within a short window into one "upstream power
    loss" event, since a breaker, PDH channel group or main lead is then the
    likely cause rather than each device.
    """
    events: List[Event] = []
    for key in sorted(get_keys_cached(df)):
        m = _DEVICE_KEY_RE.match(str(key))
        if not m or m.group(2) != "UpTime":
            continue
        series = get_numeric_cached(df, key)
        if len(series) < 2:
            continue
        values = series.to_numpy()
        ts = series.index.to_numpy()
        for i in np.flatnonzero(np.diff(values) < 0):
            t = int(ts[i + 1])
            events.append(Event(
                type="reboot", device=m.group(1), start_us=t, end_us=t, severity=2,
                detail=f"UpTime went from {values[i]:.1f}s to {values[i + 1]:.1f}s at {sg.fmt_time(t)} (device restarted)",
            ))

    boots = [(e.start_us, e.device) for e in events]
    boots += [(e.start_us, e.device) for e in fault_flag_events(df) if e.type == "fault:BootDuringEnable"]
    boots.sort()
    window_us = float(get_threshold("faults.power_loss_cluster.window_s", 0.5)) * US
    min_devices = int(get_threshold("faults.power_loss_cluster.min_devices", 3))
    i = 0
    while i < len(boots):
        j = i
        devices = {boots[i][1]}
        while j + 1 < len(boots) and boots[j + 1][0] - boots[i][0] <= window_us:
            j += 1
            devices.add(boots[j][1])
        if len(devices) >= min_devices:
            names = ", ".join(sorted(device_name(d) for d in devices))
            events.append(Event(
                type="power_loss_upstream", device="bus", start_us=boots[i][0], end_us=boots[j][0],
                severity=2,
                detail=f"{len(devices)} devices restarted together at {sg.fmt_time(boots[i][0])}: {names}",
            ))
            i = j + 1
        else:
            i += 1
    return events


def reboot_events(df: pd.DataFrame) -> List[Event]:
    return get_derived_cached(df, "events:reboots", _detect_reboots)


# ── Bus voltage ───────────────────────────────────────────────────────────────
def _resolve_prefix(df: pd.DataFrame, dev: Device) -> Optional[str]:
    return device_present(df, dev.prefixes)


def _build_bus(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    """Bus voltage (median of all motor SupplyVoltage) and total supply current on a common grid."""
    grid_s = float(get_threshold("power.bus_grid_s", 0.02))
    volts: List[pd.Series] = []
    amps: List[pd.Series] = []
    for dev in MOTOR_DEVICES:
        prefix = _resolve_prefix(df, dev)
        if prefix is None:
            continue
        v = get_numeric_cached(df, prefix + "SupplyVoltage")
        if not v.empty:
            volts.append(v)
        a = get_numeric_cached(df, prefix + "SupplyCurrent")
        if not a.empty:
            amps.append(a)
    if not volts:
        return None
    start = min(int(s.index[0]) for s in volts)
    end = max(int(s.index[-1]) for s in volts)
    grid = sg.make_grid(start, end, grid_s)
    max_gap = float(get_threshold("power.resample_max_gap_s", 1.0))
    vmat = np.vstack([sg.resample(s, grid, max_gap) for s in volts])
    with np.errstate(all="ignore"):
        voltage = np.nanmedian(vmat, axis=0)
    frame = pd.DataFrame({"voltage": voltage}, index=pd.Index(grid, name="Timestamp"))
    frame["n_voltage"] = np.sum(~np.isnan(vmat), axis=0)
    if amps:
        amat = np.vstack([sg.resample(s, grid, max_gap) for s in amps])
        frame["n_current"] = np.sum(~np.isnan(amat), axis=0)
        frame["current"] = np.where(frame["n_current"] > 0, np.nansum(amat, axis=0), np.nan)
    else:
        frame["n_current"] = 0
        frame["current"] = np.nan
    return frame


def bus_frame(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    """Cached bus voltage / total current frame; None when no motor logged SupplyVoltage."""
    return get_derived_cached(df, "bus_frame", _build_bus)


def _detect_low_voltage(df: pd.DataFrame) -> List[Event]:
    """Dips of the bus voltage below the warning level while the robot is enabled.

    A dip is critical when the voltage stays below the critical level for at
    least power.low_voltage.critical_hold_s.
    """
    bus = bus_frame(df)
    if bus is None:
        return []
    warn_v = float(get_threshold("power.low_voltage.warning_v", 8.0))
    crit_v = float(get_threshold("power.low_voltage.critical_v", 7.0))
    hold_s = float(get_threshold("power.low_voltage.critical_hold_s", 0.1))
    voltage = bus["voltage"].dropna()
    enabled = sg.enabled_windows(df)
    dips = sg.clip_intervals(sg.below_intervals(voltage, warn_v), enabled)
    crit = sg.clip_intervals(sg.below_intervals(voltage, crit_v), enabled)
    events: List[Event] = []
    ts = voltage.index.to_numpy()
    vals = voltage.to_numpy()
    for start, end in dips:
        sel = (ts >= start) & (ts <= end)
        if not sel.any():
            continue
        v_min = float(vals[sel].min())
        held = max((min(e, end) - max(s, start) for s, e in crit if e > start and s < end), default=0) / US
        severity = 2 if held >= hold_s else 1
        events.append(Event(
            type="low_voltage", device="bus", start_us=int(start), end_us=int(end), severity=severity,
            detail=f"bus below {warn_v:.1f} V for {(end - start) / US:.2f}s at {sg.fmt_time(start)}, "
                   f"min {v_min:.2f} V" + (f", below {crit_v:.1f} V for {held:.2f}s" if held > 0 else ""),
        ))
    return events


def low_voltage_events(df: pd.DataFrame) -> List[Event]:
    return get_derived_cached(df, "events:low_voltage", _detect_low_voltage)


# ── Missing devices and frame gaps ────────────────────────────────────────────
def missing_devices(df: pd.DataFrame) -> List[Device]:
    """Manifest devices with no key at all in the log."""
    return [d for d in EXPECTED_DEVICES if _resolve_prefix(df, d) is None]


def _reference_series(df: pd.DataFrame, prefix: str) -> Optional[pd.Series]:
    """The most frequently logged signal of a device; its arrival times stand for the device."""
    best: Optional[pd.Series] = None
    for key in get_keys_cached(df):
        if not str(key).startswith(prefix):
            continue
        raw = get_raw_cached(df, key)
        if best is None or len(raw) > len(best):
            best = raw
    return best


def _device_gaps(df: pd.DataFrame) -> Dict[str, Tuple[List[sg.Interval], float]]:
    """{device tag: (gaps, nominal period s)} for every manifest device in the log."""
    min_gap_s = float(get_threshold("devices.frame_gap.min_gap_s", 0.1))
    periods = float(get_threshold("devices.frame_gap.periods", 5))
    out: Dict[str, Tuple[List[sg.Interval], float]] = {}
    log_end = int(df.index.max()) if len(df.index) else 0
    tail_s = float(get_threshold("devices.frame_gap.end_of_log_s", 0.5))
    for dev in EXPECTED_DEVICES:
        prefix = _resolve_prefix(df, dev)
        if prefix is None:
            continue
        ref = _reference_series(df, prefix)
        if ref is None or len(ref) < 5:
            continue
        ts = ref.index.to_numpy().astype(np.int64)
        diffs = np.diff(ts)
        period = float(np.median(diffs))
        threshold = max(min_gap_s * US, periods * period)
        gaps = [(int(ts[i]), int(ts[i + 1])) for i in np.flatnonzero(diffs > threshold)]
        # A device that stops reporting before the log ends is a gap to end of log.
        if log_end - int(ts[-1]) > max(threshold, tail_s * US):
            gaps.append((int(ts[-1]), log_end))
        out[prefix.split("/")[1]] = (gaps, period / US)
    return out


def _detect_frame_gaps(df: pd.DataFrame) -> List[Event]:
    """CAN loss: missing devices, per-device frame gaps and whole-bus dropouts.

    A gap is a silence longer than max(min_gap_s, periods x the device's own
    median frame period).  When most devices are silent over the same span it
    is reported once as a bus dropout instead of once per device.
    """
    events: List[Event] = []
    for dev in missing_devices(df):
        events.append(Event(
            type="device_missing", device=f"{dev.log_types[0]}-{dev.can_id}", start_us=0, end_us=0,
            severity=2, detail=f"{dev.name} has no data in this log",
        ))

    gaps = _device_gaps(df)
    if not gaps:
        return events
    bus_fraction = float(get_threshold("devices.bus_dropout.device_fraction", 0.8))
    crit_s = float(get_threshold("devices.frame_gap.critical_s", 0.5))
    boot_window_us = float(get_threshold("devices.frame_gap.boot_after_s", 2.0)) * US
    n_devices = len(gaps)

    # Whole-bus dropouts: sweep gap boundaries and find spans where enough devices are silent.
    boundaries = sorted({t for g, _ in gaps.values() for s, e in g for t in (s, e)})
    bus_spans: List[sg.Interval] = []
    for lo, hi in zip(boundaries, boundaries[1:]):
        silent = sum(1 for g, _ in gaps.values() if any(s <= lo and e >= hi for s, e in g))
        if n_devices >= 3 and silent >= math.ceil(bus_fraction * n_devices):
            if bus_spans and bus_spans[-1][1] == lo:
                bus_spans[-1] = (bus_spans[-1][0], hi)
            else:
                bus_spans.append((lo, hi))
    for start, end in bus_spans:
        dur = (end - start) / US
        events.append(Event(
            type="bus_dropout", device="bus", start_us=start, end_us=end,
            severity=2 if dur >= crit_s else 1,
            detail=f"no frames from at least {bus_fraction:.0%} of devices for {dur:.2f}s at {sg.fmt_time(start)}",
        ))

    boot_times: Dict[str, List[int]] = {}
    for e in fault_flag_events(df):
        if e.type == "fault:BootDuringEnable":
            boot_times.setdefault(e.device, []).append(e.start_us)
    for e in reboot_events(df):
        if e.type == "reboot":
            boot_times.setdefault(e.device, []).append(e.start_us)

    enabled = sg.enabled_windows(df)
    for device, (device_gaps, period_s) in sorted(gaps.items()):
        for start, end in device_gaps:
            if any(bs <= start and be >= end for bs, be in bus_spans):
                continue
            dur = (end - start) / US
            booted = any(end - 1 <= t <= end + boot_window_us for t in boot_times.get(device, []))
            cause = "restart flagged after the gap, suspect power" if booted else "no restart flagged, suspect CAN wiring"
            when = ""
            if enabled is not None:
                when = " while enabled" if (sg.in_windows(start, enabled) or sg.in_windows(end, enabled)) else " while disabled"
            events.append(Event(
                type="frame_gap", device=device, start_us=start, end_us=end,
                severity=2 if (dur >= crit_s or booted) else 1,
                detail=f"no frames for {dur:.2f}s at {sg.fmt_time(start)}{when} "
                       f"(normal period {period_s * 1000:.0f} ms); {cause}",
            ))
    return events


def frame_gap_events(df: pd.DataFrame) -> List[Event]:
    return get_derived_cached(df, "events:frame_gaps", _detect_frame_gaps)


# ── Feedback loss / stall ─────────────────────────────────────────────────────
def _detect_stalls(df: pd.DataFrame) -> List[Event]:
    """Motor driven hard while its velocity reads exactly zero.

    Stator current and applied voltage above the thresholds with velocity at
    exactly 0 for the hold time means either a mechanical stall or a rotor
    sensor that stopped reporting.  The log cannot tell the two apart, so the
    event is a warning.
    """
    min_current = float(get_threshold("faults.stall.min_stator_current_a", 10.0))
    min_voltage = float(get_threshold("faults.stall.min_motor_voltage_v", 2.0))
    hold_s = float(get_threshold("faults.stall.hold_s", 0.25))
    events: List[Event] = []
    for dev in MOTOR_DEVICES:
        prefix = _resolve_prefix(df, dev)
        if prefix is None:
            continue
        vel = get_numeric_cached(df, prefix + "Velocity")
        cur = get_numeric_cached(df, prefix + "StatorCurrent")
        volt = get_numeric_cached(df, prefix + "MotorVoltage")
        if len(vel) < 2 or cur.empty or volt.empty:
            continue
        grid = vel.index.to_numpy().astype(np.int64)
        cur_g = sg.resample(cur, grid, 1.0)
        volt_g = sg.resample(volt, grid, 1.0)
        with np.errstate(invalid="ignore"):
            suspect = (vel.to_numpy() == 0.0) & (np.abs(cur_g) > min_current) & (np.abs(volt_g) > min_voltage)
        for start, end in sg.active_intervals(pd.Series(suspect.astype(float), index=vel.index)):
            dur = (end - start) / US
            if dur < hold_s:
                continue
            sel = (grid >= start) & (grid <= end)
            events.append(Event(
                type="stall_or_feedback_loss", device=prefix.split("/")[1], start_us=start, end_us=end,
                severity=1,
                detail=f"velocity exactly 0 for {dur:.2f}s at {sg.fmt_time(start)} with "
                       f"{float(np.nanmean(np.abs(cur_g[sel]))):.0f} A stator and "
                       f"{float(np.nanmean(np.abs(volt_g[sel]))):.1f} V applied (stall or lost rotor feedback)",
            ))
    return events


def stall_events(df: pd.DataFrame) -> List[Event]:
    return get_derived_cached(df, "events:stalls", _detect_stalls)


# ── Setpoints ─────────────────────────────────────────────────────────────────
def _detect_bad_setpoints(df: pd.DataFrame) -> List[Event]:
    """Setpoints that cannot be right: non-finite closed-loop references and
    swerve module speed targets above the drivetrain's top speed."""
    events: List[Event] = []
    for key in sorted(get_keys_cached(df)):
        m = _DEVICE_KEY_RE.match(str(key))
        if not m or m.group(2) != "ClosedLoopReference":
            continue
        raw = get_raw_cached(df, key)
        values = pd.to_numeric(raw, errors="coerce").to_numpy(dtype=float)
        bad = ~np.isfinite(values)
        for start, end in sg.active_intervals(pd.Series(bad.astype(float), index=raw.index)):
            events.append(Event(
                type="setpoint_not_finite", device=m.group(1), start_us=start, end_us=end, severity=2,
                detail=f"ClosedLoopReference was NaN or infinite at {sg.fmt_time(start)}",
            ))

    targets = get_array_series_cached(df, "DriveState/ModuleTargets")
    if len(targets):
        factor = float(get_threshold("faults.setpoints.module_speed_factor", 1.1))
        limit = SWERVE_SPEED_AT_12V * factor
        ts = targets.index.to_numpy()
        peak = np.array([
            float(np.max(np.abs(a[1::2]))) if len(a) >= 2 and np.all(np.isfinite(a)) else np.inf
            for a in targets.to_numpy()
        ])
        over = peak > limit
        for start, end in sg.active_intervals(pd.Series(over.astype(float), index=ts)):
            sel = (ts >= start) & (ts <= end)
            worst = float(np.max(peak[sel]))
            finite = np.isfinite(worst)
            events.append(Event(
                type="setpoint_out_of_range" if finite else "setpoint_not_finite",
                device="swerve", start_us=int(start), end_us=int(end), severity=1 if finite else 2,
                detail=(f"module speed target {worst:.2f} m/s at {sg.fmt_time(start)}, above "
                        f"{limit:.2f} m/s ({factor:.2f} x speed at 12 V)") if finite
                       else f"module target was NaN or infinite at {sg.fmt_time(start)}",
            ))
    return events


def setpoint_events(df: pd.DataFrame) -> List[Event]:
    return get_derived_cached(df, "events:setpoints", _detect_bad_setpoints)


# ── Enable state ──────────────────────────────────────────────────────────────
def _detect_enable(df: pd.DataFrame) -> List[Event]:
    """Mid-log disables and logs that end while still enabled.

    Both are inferred from RobotEnable alone.  The cause (comms loss, e-stop,
    code restart, power loss) needs Driver Station or roboRIO data this
    pipeline does not ingest yet, so these are warnings.
    """
    series = sg.robot_enable_series(df)
    if series is None or series.empty:
        return []
    windows = sg.active_intervals(series)
    events: List[Event] = []
    for (s0, e0), (s1, e1) in zip(windows, windows[1:]):
        events.append(Event(
            type="disabled_mid_log", device="robot", start_us=e0, end_us=s1, severity=0,
            detail=f"disabled for {(s1 - e0) / US:.2f}s at {sg.fmt_time(e0)} between two enabled periods",
        ))
    last_ts = int(series.index[-1])
    if windows and windows[-1][1] == last_ts and series.iloc[-1] != 0:
        events.append(Event(
            type="ended_while_enabled", device="robot", start_us=last_ts, end_us=last_ts, severity=1,
            detail=f"log ends at {sg.fmt_time(last_ts)} with the robot still enabled "
                   f"(power loss, code crash or logger stopped early)",
        ))
    return events


def enable_events(df: pd.DataFrame) -> List[Event]:
    return get_derived_cached(df, "events:enable", _detect_enable)


def enabled_seconds(df: pd.DataFrame) -> Optional[float]:
    windows = sg.enabled_windows(df)
    if windows is None:
        return None
    return sg.total_seconds(windows)


# ── Everything ────────────────────────────────────────────────────────────────
def all_events(df: pd.DataFrame) -> List[Event]:
    """Every event from every detector, ordered by time."""
    events = (
        fault_flag_events(df) + reboot_events(df) + low_voltage_events(df)
        + frame_gap_events(df) + stall_events(df) + setpoint_events(df) + enable_events(df)
    )
    return sorted(events, key=lambda e: (e.start_us, e.device, e.type))
