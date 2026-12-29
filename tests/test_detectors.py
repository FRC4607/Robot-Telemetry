"""Detector behaviour on synthetic logs.  Each test injects one fault into a
healthy log and checks the events that come out."""

import numpy as np
import pytest

from analysis import detectors as det
from conftest import healthy_log, set_flag
from wpilog_writer import times

FL_DRIVE = "Phoenix6/TalonFX-23/"
PIGEON = "Phoenix6/Pigeon2-0/"


def _types(events):
    return sorted(e.type for e in events)


def test_healthy_log_has_no_events(healthy):
    df = healthy.dataframe()
    assert det.all_events(df) == []
    assert det.missing_devices(df) == []
    assert det.enabled_seconds(df) == pytest.approx(26.0, abs=0.3)


# ── fault flags ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("fault_type", ["boolean", "int64", "double"])
def test_brownout_of_one_sample_is_a_critical_event(fault_type):
    # Review issue 10: 200 ms brownout on every Talon at 4 Hz fault sampling
    # scored green at 1.2% of samples.
    log = healthy_log(fault_type=fault_type)
    set_flag(log, "/Fault_BridgeBrownout", 10.0, 10.2)
    events = det.fault_flag_events(log.dataframe())
    brownouts = [e for e in events if e.type == "fault:BridgeBrownout"]
    assert len(brownouts) == 21   # 19 TalonFX + 2 TalonFXS hoods
    assert all(e.severity == 2 and e.start_us == 10_000_000 for e in brownouts)
    assert "while enabled" in brownouts[0].detail


def test_fault_flags_are_read_on_every_device_type(healthy):
    set_flag(healthy, "/Fault_BadMagnet", 5.0, 6.0, "Phoenix6/CANcoder-22/")
    set_flag(healthy, "/Fault_Hardware", 5.0, 6.0, PIGEON)
    set_flag(healthy, "/Fault_Undervoltage", 5.0, 6.0, "Phoenix6/TalonFXS-8/")
    events = det.fault_flag_events(healthy.dataframe())
    assert {(e.device, e.type) for e in events} == {
        ("CANcoder-22", "fault:BadMagnet"),
        ("Pigeon2-0", "fault:Hardware"),
        ("TalonFXS-8", "fault:Undervoltage"),
    }


def test_sticky_fault_counts_only_when_it_becomes_set(healthy):
    ts = times(0, 30, 4)
    healthy.add(FL_DRIVE + "StickyFault_BridgeBrownout", ts, (ts >= 12e6), "boolean")       # sets mid-log
    healthy.add("Phoenix6/TalonFX-22/StickyFault_BridgeBrownout", ts, [True] * len(ts), "boolean")  # old news
    sticky = [e for e in det.fault_flag_events(healthy.dataframe()) if e.type.startswith("sticky:")]
    assert [(e.device, e.start_us) for e in sticky] == [("TalonFX-23", 12_000_000)]


def test_sensor_flag_during_boot_is_a_warning_but_critical_when_enabled(healthy):
    # RemoteSensorDataInvalid is commonly set until the remote sensor is seen at boot.
    set_flag(healthy, "/Fault_RemoteSensorDataInvalid", 0.0, 1.0, FL_DRIVE)              # disabled
    set_flag(healthy, "/Fault_RemoteSensorDataInvalid", 10.0, 10.5, "Phoenix6/TalonFX-22/")  # enabled
    set_flag(healthy, "/Fault_Hardware", 0.0, 1.0, "Phoenix6/TalonFX-0/")                # never capped
    by_device = {e.device: e.severity for e in det.fault_flag_events(healthy.dataframe())}
    assert by_device == {"TalonFX-23": 1, "TalonFX-22": 2, "TalonFX-0": 2}


def test_routine_flags_are_informational(healthy):
    ts = times(0, 30, 4)
    healthy.add(FL_DRIVE + "Fault_StatorCurrLimit", ts, (ts >= 5e6) & (ts < 6e6), "boolean")
    healthy.add(FL_DRIVE + "Fault_SomethingNew", ts, (ts >= 5e6) & (ts < 6e6), "boolean")
    by_type = {e.type: e.severity for e in det.fault_flag_events(healthy.dataframe())}
    assert by_type == {"fault:StatorCurrLimit": 0, "fault:SomethingNew": 1}


# ── restarts ─────────────────────────────────────────────────────────────────
def test_uptime_reset_is_a_reboot(healthy):
    healthy.override("/UpTime", 15.0, 31.0, 0.5, PIGEON)
    events = det.reboot_events(healthy.dataframe())
    assert _types(events) == ["reboot"]
    assert events[0].device == "Pigeon2-0" and events[0].start_us == 15_000_000


def test_several_devices_booting_together_is_one_upstream_event(healthy):
    for dev in ("TalonFX-23", "TalonFX-22", "TalonFX-0", "TalonFX-1"):
        set_flag(healthy, "/Fault_BootDuringEnable", 12.0, 12.5, f"Phoenix6/{dev}/")
    events = det.reboot_events(healthy.dataframe())
    assert _types(events) == ["power_loss_upstream"]
    assert events[0].severity == 2 and "4 devices" in events[0].detail


# ── bus voltage ──────────────────────────────────────────────────────────────
def test_voltage_dip_levels(healthy):
    healthy.override("/SupplyVoltage", 10.0, 10.3, 7.6)   # warning: below 8.0, above 7.0
    healthy.override("/SupplyVoltage", 20.0, 20.4, 6.5)   # critical: below 7.0 for 0.4 s
    healthy.override("/SupplyVoltage", 0.5, 1.0, 6.0)     # disabled: ignored
    events = det.low_voltage_events(healthy.dataframe())
    assert [(e.severity, round(e.start_us / 1e6)) for e in events] == [(1, 10), (2, 20)]
    assert events[1].duration_s == pytest.approx(0.4, abs=0.06)


def test_bus_voltage_is_the_median_not_one_device(healthy):
    healthy.override("/SupplyVoltage", 10.0, 12.0, 5.0, "Phoenix6/TalonFX-0/")   # one bad connection
    df = healthy.dataframe()
    assert det.low_voltage_events(df) == []
    assert float(det.bus_frame(df)["voltage"].min()) > 9.0


# ── CAN loss ─────────────────────────────────────────────────────────────────
def test_missing_device(healthy):
    healthy.remove_keys("Phoenix6/TalonFX-0/")
    df = healthy.dataframe()
    assert [d.name for d in det.missing_devices(df)] == ["FR Drive"]
    events = det.frame_gap_events(df)
    assert [(e.type, e.device, e.severity) for e in events] == [("device_missing", "TalonFX-0", 2)]


@pytest.mark.parametrize("gap_s,severity", [(0.3, 1), (1.0, 2)])
def test_single_device_frame_gap(gap_s, severity):
    log = healthy_log()
    log.remove_window(FL_DRIVE, 10.0, 10.0 + gap_s)
    events = det.frame_gap_events(log.dataframe())
    assert len(events) == 1
    e = events[0]
    assert (e.type, e.device, e.severity) == ("frame_gap", "TalonFX-23", severity)
    assert e.duration_s == pytest.approx(gap_s, abs=0.05)
    assert "suspect CAN wiring" in e.detail


def test_gap_followed_by_boot_flag_points_at_power(healthy):
    healthy.remove_window(FL_DRIVE, 10.0, 10.3)
    set_flag(healthy, "/Fault_BootDuringEnable", 10.3, 11.0, FL_DRIVE)
    gaps = [e for e in det.frame_gap_events(healthy.dataframe()) if e.type == "frame_gap"]
    assert len(gaps) == 1 and gaps[0].severity == 2 and "suspect power" in gaps[0].detail


def test_normal_jitter_is_not_a_gap(healthy):
    healthy.remove_window(FL_DRIVE, 10.0, 10.06)   # three missed 20 ms frames
    assert det.frame_gap_events(healthy.dataframe()) == []


def test_whole_bus_dropout_is_reported_once(healthy):
    healthy.remove_window("Phoenix6/", 10.0, 10.3)
    events = det.frame_gap_events(healthy.dataframe())
    assert _types(events) == ["bus_dropout"]
    assert events[0].duration_s == pytest.approx(0.3, abs=0.05)


def test_device_that_stops_before_log_end(healthy):
    healthy.remove_window(FL_DRIVE, 20.0, 31.0)
    events = det.frame_gap_events(healthy.dataframe())
    assert len(events) == 1 and events[0].severity == 2
    assert events[0].duration_s == pytest.approx(10.0, abs=0.3)


# ── feedback loss / setpoints / enable ───────────────────────────────────────
def test_stall_or_lost_feedback(healthy):
    healthy.override("/Velocity", 10.0, 10.5, 0.0, FL_DRIVE)
    healthy.override("/StatorCurrent", 10.0, 10.5, 40.0, FL_DRIVE)
    events = det.stall_events(healthy.dataframe())
    assert [(e.type, e.device, e.severity) for e in events] == [("stall_or_feedback_loss", "TalonFX-23", 1)]


def test_short_zero_velocity_is_not_a_stall(healthy):
    healthy.override("/Velocity", 10.0, 10.1, 0.0, FL_DRIVE)
    assert det.stall_events(healthy.dataframe()) == []


def test_non_finite_and_out_of_range_setpoints(healthy):
    ts = times(0, 30, 50)
    ref = np.full(len(ts), 1.0)
    ref[500:510] = np.nan
    healthy.add(FL_DRIVE + "ClosedLoopReference", ts, ref)
    targets = [[0.0, 2.0] * 4 for _ in ts]
    for i in range(700, 720):
        targets[i] = [0.0, 9.0] * 4            # 9 m/s on a 5.12 m/s drivetrain
    healthy.add("DriveState/ModuleTargets", ts, targets, "double[]")
    events = det.setpoint_events(healthy.dataframe())
    assert {(e.type, e.device, e.severity) for e in events} == {
        ("setpoint_not_finite", "TalonFX-23", 2),
        ("setpoint_out_of_range", "swerve", 1),
    }


def test_log_that_ends_enabled():
    log = healthy_log()
    log.override("/RobotEnable", 0.0, 2.0, 0)
    log.override("/RobotEnable", 2.0, 31.0, 1)
    events = det.enable_events(log.dataframe())
    assert _types(events) == ["ended_while_enabled"]


def test_disable_between_auto_and_teleop_is_informational(healthy):
    healthy.override("/RobotEnable", 10.0, 11.0, 0)
    events = det.enable_events(healthy.dataframe())
    assert [(e.type, e.severity) for e in events] == [("disabled_mid_log", 0)]
