"""Shared fixtures: a synthetic "healthy match" log builder.

The robot layout comes from config/device_map.py, so the fixtures follow the
device map when it changes.
"""

from __future__ import annotations

import os
import sys
import tempfile

import numpy as np
import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Database-backed tests use a throwaway SQLite file, or the database named by
# TEST_DB_URL (for example a scratch PostgreSQL database; its metrics and
# events tables are emptied by the tests).  This must be set before anything
# imports db.engine.
_DB_DIR = tempfile.mkdtemp(prefix="robot-telemetry-test-")
os.environ["RUN_DB_URL"] = os.environ.get("TEST_DB_URL") or f"sqlite:///{os.path.join(_DB_DIR, 'test.sqlite')}"

from wpilog_writer import SyntheticLog, times  # noqa: E402
from config.device_map import EXPECTED_DEVICES  # noqa: E402

MATCH_SECONDS = 30.0
ENABLE_START = 2.0
ENABLE_END = 28.0


def healthy_log(duration_s: float = MATCH_SECONDS, fault_type: str = "boolean") -> SyntheticLog:
    """Every expected device present, enabled from 2 s to duration-2 s, no faults.

    Motors report at 50 Hz, fault flags at 4 Hz (the Phoenix default for
    fault frames), which is the case the old percent-of-samples maths hid.
    """
    log = SyntheticLog()
    en0, en1 = ENABLE_START, duration_s - 2.0
    fast = times(0.0, duration_s, 50.0)
    slow = times(0.0, duration_s, 4.0)
    enabled_fast = ((fast >= en0 * 1e6) & (fast < en1 * 1e6))
    enabled_slow = ((slow >= en0 * 1e6) & (slow < en1 * 1e6))

    for dev in EXPECTED_DEVICES:
        prefix = f"Phoenix6/{dev.log_types[0]}-{dev.can_id}/"
        if dev.kind == "motor":
            current = np.where(enabled_fast, 8.0, 0.0)
            log.add(prefix + "StatorCurrent", fast, current)
            log.add(prefix + "SupplyCurrent", fast, current * 0.5)
            log.add(prefix + "MotorVoltage", fast, np.where(enabled_fast, 6.0, 0.0))
            log.add(prefix + "SupplyVoltage", fast, 12.6 - 0.02 * current * 0.5 * 19)
            log.add(prefix + "Velocity", fast, np.where(enabled_fast, 40.0, 0.0))
            log.add(prefix + "Position", fast, np.cumsum(np.where(enabled_fast, 40.0 / 50.0, 0.0)))
            log.add(prefix + "RobotEnable", slow, enabled_slow.astype(int), "int64")
            for flag in ("Fault_BridgeBrownout", "Fault_Hardware", "Fault_DeviceTemp",
                         "Fault_ProcTemp", "Fault_Undervoltage", "Fault_BootDuringEnable",
                         "Fault_RemoteSensorDataInvalid", "Fault_UnstableSupplyV"):
                _add_flag(log, prefix + flag, slow, fault_type)
        elif dev.kind == "cancoder":
            log.add(prefix + "Position", fast, np.linspace(0, 1, len(fast)))
            log.add(prefix + "Velocity", fast, np.zeros(len(fast)))
            for flag in ("Fault_BadMagnet", "Fault_Hardware", "Fault_BootDuringEnable", "Fault_Undervoltage"):
                _add_flag(log, prefix + flag, slow, fault_type)
        elif dev.kind == "pigeon":
            log.add(prefix + "AngularVelocityZWorld", fast, np.zeros(len(fast)))
            log.add(prefix + "Yaw", fast, np.zeros(len(fast)))
            log.add(prefix + "UpTime", slow, slow / 1e6 + 100.0)
            for flag in ("Fault_Hardware", "Fault_BootDuringEnable", "Fault_Undervoltage"):
                _add_flag(log, prefix + flag, slow, fault_type)
    return log


def _add_flag(log: SyntheticLog, key: str, ts, fault_type: str):
    if fault_type == "boolean":
        log.add(key, ts, [False] * len(ts), "boolean")
    else:
        log.add(key, ts, [0] * len(ts), fault_type)


def set_flag(log: SyntheticLog, key_suffix: str, t0_s: float, t1_s: float, key_prefix: str = "Phoenix6/"):
    """Set a fault flag for [t0, t1) on every matching key (boolean or integer typed)."""
    log.override(key_suffix, t0_s, t1_s, 1, key_prefix)


def run_group(name: str, df):
    """Evaluate one metric group file exactly as run.py loads it; returns {metric: (severity, text)}."""
    import importlib.util

    path = os.path.join(REPO_ROOT, "groups", f"{name}.py")
    spec = importlib.util.spec_from_file_location(f"group_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return {metric: fn(df) for metric, fn in module.defineMetrics().items()}


def group_names():
    return sorted(
        f[:-3] for f in os.listdir(os.path.join(REPO_ROOT, "groups"))
        if f.endswith(".py") and not f.startswith("_")
    )


@pytest.fixture
def healthy():
    return healthy_log()


@pytest.fixture
def repo_root():
    return REPO_ROOT
