"""Helpers shared by the metric groups in groups/.

Stoplight values used across the project:

     2  critical (red)
     1  warning (yellow)
     0  ok (green)
    -1  not evaluated: the signal is not in this log (for example a Pro-only
        signal in an unlicensed log).  Neutral, but counted on the dashboard.
    -2  the metric raised an exception (set by run.py, never by a group)

A manifest device with no data at all is not "not evaluated": it is a fault
and reports 2, "no data".
"""

from __future__ import annotations

import re
from typing import Optional, Tuple

import pandas as pd

from config.device_map import MOTORS_BY_ID, device_name
from config.metric_thresholds import get_threshold
from metric_cache import device_present, get_numeric_cached

NOT_EVALUATED = -1
METRIC_ERROR = -2

_PHOENIX_KEY_RE = re.compile(r"^(Phoenix6/([^/]+)/)(.+)$")


def current_window_s() -> float:
    return float(get_threshold("shared.current_window_s", 0.2))


def voltage_window_s() -> float:
    return float(get_threshold("shared.voltage_window_s", 0.1))


def edge_window_s() -> float:
    return float(get_threshold("shared.edge_window_s", 1.0))


def missing(df: pd.DataFrame, *keys: str, note: Optional[str] = None) -> Tuple[int, str]:
    """Result for a metric whose input signal(s) are empty.

    If the device that owns any of the keys has no data at all in the log, the
    device is missing: red.  If the device is there and only this signal is
    absent, the metric is not evaluated: -1.
    """
    absent_signal = None
    for key in keys:
        m = _PHOENIX_KEY_RE.match(key)
        if not m:
            absent_signal = absent_signal or key
            continue
        prefix, tag, signal = m.group(1), m.group(2), m.group(3)
        if device_present(df, (prefix,)) is None:
            name = device_name(tag)
            label = f"{name} ({tag})" if name != tag else tag
            return 2, f"no data: {label} absent from log"
        if absent_signal is None and get_numeric_cached(df, key).empty:
            absent_signal = signal
    text = f"signal not in log: {absent_signal or 'unknown'}"
    if note:
        text += f" ({note})"
    return NOT_EVALUATED, text


def motor_prefix(df: pd.DataFrame, device_id: int) -> str:
    """Key prefix for a motor controller, resolving TalonFX vs TalonFXS from the log.

    Falls back to the manifest's first candidate when the device is absent, so
    `missing()` names the type the robot code uses.
    """
    dev = MOTORS_BY_ID.get(device_id)
    if dev is None:
        return f"Phoenix6/TalonFX-{device_id}/"
    return device_present(df, dev.prefixes) or dev.prefixes[0]


def motor_key(df: pd.DataFrame, device_id: int, signal: str) -> str:
    return motor_prefix(df, device_id) + signal
