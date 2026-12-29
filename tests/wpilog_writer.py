"""Minimal WPILOG writer for building synthetic test logs.

Only what the tests need: scalar double / int64 / boolean / string entries and
double[] arrays, with explicit microsecond timestamps.  Records are written in
timestamp order, like a real log.
"""

from __future__ import annotations

import struct
from typing import Dict, Iterable, List, Tuple

import numpy as np

_HEADER_BYTE = (4 - 1) | ((4 - 1) << 2) | ((8 - 1) << 4)  # 4-byte id, 4-byte size, 8-byte ts


def _record(entry: int, ts_us: int, payload: bytes) -> bytes:
    return (
        bytes([_HEADER_BYTE])
        + struct.pack("<I", entry)
        + struct.pack("<I", len(payload))
        + struct.pack("<Q", ts_us)
        + payload
    )


def _inner_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("<I", len(b)) + b


class SyntheticLog:
    """Collects samples per key, then serialises them as one WPILOG file."""

    def __init__(self):
        self._types: Dict[str, str] = {}
        self._samples: List[Tuple[int, str, object]] = []

    # ── adding data ───────────────────────────────────────────────────────
    def add(self, key: str, ts_us: Iterable[int], values: Iterable, type_: str = "double") -> "SyntheticLog":
        self._types.setdefault(key, type_)
        for t, v in zip(ts_us, values):
            self._samples.append((int(t), key, v))
        return self

    def add_const(self, key: str, t0_s: float, t1_s: float, hz: float, value, type_: str = "double") -> "SyntheticLog":
        ts = times(t0_s, t1_s, hz)
        return self.add(key, ts, [value] * len(ts), type_)

    def remove_window(self, key_prefix: str, t0_s: float, t1_s: float) -> "SyntheticLog":
        """Drop every sample of keys starting with key_prefix inside [t0, t1)."""
        lo, hi = int(t0_s * 1e6), int(t1_s * 1e6)
        self._samples = [
            s for s in self._samples
            if not (s[1].startswith(key_prefix) and lo <= s[0] < hi)
        ]
        return self

    def override(self, key_suffix: str, t0_s: float, t1_s: float, value, key_prefix: str = "") -> "SyntheticLog":
        """Replace the value of every sample in [t0, t1) on keys matching prefix + ... + suffix."""
        lo, hi = int(t0_s * 1e6), int(t1_s * 1e6)
        self._samples = [
            (t, k, value) if (k.endswith(key_suffix) and k.startswith(key_prefix) and lo <= t < hi) else (t, k, v)
            for (t, k, v) in self._samples
        ]
        return self

    def remove_keys(self, key_prefix: str) -> "SyntheticLog":
        self._samples = [s for s in self._samples if not s[1].startswith(key_prefix)]
        for k in [k for k in self._types if k.startswith(key_prefix)]:
            del self._types[k]
        return self

    # ── output ────────────────────────────────────────────────────────────
    def to_bytes(self) -> bytes:
        out = bytearray(b"WPILOG" + struct.pack("<H", 0x0100) + struct.pack("<I", 0))
        ids = {key: i + 1 for i, key in enumerate(self._types)}
        for key, type_ in self._types.items():
            payload = b"\x00" + struct.pack("<I", ids[key]) + _inner_str(key) + _inner_str(type_) + _inner_str("")
            out += _record(0, 0, payload)
        for ts, key, value in sorted(self._samples, key=lambda s: s[0]):
            type_ = self._types[key]
            if type_ == "double":
                payload = struct.pack("<d", float(value))
            elif type_ == "int64":
                payload = struct.pack("<q", int(value))
            elif type_ == "boolean":
                payload = b"\x01" if value else b"\x00"
            elif type_ == "string":
                payload = str(value).encode("utf-8")
            elif type_ == "double[]":
                payload = np.asarray(value, dtype="<f8").tobytes()
            else:
                raise ValueError(f"unsupported type {type_}")
            out += _record(ids[key], ts, payload)
        return bytes(out)

    def write(self, path) -> str:
        with open(path, "wb") as f:
            f.write(self.to_bytes())
        return str(path)

    def dataframe(self):
        """Parse the serialised log with the project's own reader."""
        from wpilog.datalog import DataLogReader
        from wpilog.dlutil import WPILogToDataFrame

        return WPILogToDataFrame(DataLogReader(self.to_bytes()))


def times(t0_s: float, t1_s: float, hz: float) -> np.ndarray:
    """Microsecond timestamps from t0 to t1 (exclusive) at hz."""
    n = int(round((t1_s - t0_s) * hz))
    return (t0_s * 1e6 + np.arange(n) * (1e6 / hz)).astype(np.int64)
