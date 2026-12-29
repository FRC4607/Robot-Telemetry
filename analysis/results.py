"""Normalising what a metric function returns.

A metric returns (severity, text).  It may also return (severity, text,
value) or (severity, text, value, unit) to state its numeric result
explicitly.  For the two-value form the number is read from the start of the
text, which covers the existing "42.3 A" / "avg 1.20 deg, peak 3.4 deg" style
results without editing every group.
"""

from __future__ import annotations

import math
import re
from typing import Any, NamedTuple, Optional, Tuple

MAX_TEXT = 1000

_LEADING_NUMBER = re.compile(
    r"^(?:avg |r=|p=)?([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)(?:\s*([^\s,;()]+))?"
)
_UNIT = re.compile(r"^[A-Za-z%°µ][A-Za-z%°µ/²0-9]{0,15}$")
_NOT_UNITS = {"to", "of", "on", "in", "x", "event", "events", "dip", "dips", "gap", "gaps", "brownouts", "dropout"}


class MetricResult(NamedTuple):
    severity: int
    text: str
    value: Optional[float]
    unit: Optional[str]


def parse_value(text: str) -> Tuple[Optional[float], Optional[str]]:
    """Leading number and unit of a result string, or (None, None)."""
    m = _LEADING_NUMBER.match(text.strip())
    if not m:
        return None, None
    try:
        value = float(m.group(1))
    except ValueError:
        return None, None
    if not math.isfinite(value):
        return None, None
    unit = m.group(2)
    if unit is None or not _UNIT.match(unit) or unit.lower() in _NOT_UNITS:
        unit = None
    return value, unit


def normalise(raw: Any) -> MetricResult:
    """Turn a metric function's return value into a MetricResult."""
    if not isinstance(raw, tuple) or len(raw) < 2:
        raise TypeError(f"metric returned {raw!r}, expected (severity, text[, value[, unit]])")
    severity, text = int(raw[0]), str(raw[1])
    if len(raw) >= 3:
        value = raw[2]
        value = float(value) if value is not None and math.isfinite(float(value)) else None
        unit = str(raw[3]) if len(raw) >= 4 and raw[3] is not None else None
    elif severity in (-1, -2):
        value, unit = None, None
    else:
        value, unit = parse_value(text)
    if len(text) > MAX_TEXT:
        text = text[: MAX_TEXT - 3] + "..."
    return MetricResult(severity, text, value, unit)
