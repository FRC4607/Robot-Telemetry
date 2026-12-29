"""Metric groups evaluated the way run.py evaluates them."""

import numpy as np
import pytest

from analysis.results import normalise
from conftest import group_names, healthy_log, run_group, set_flag
from wpilog_writer import SyntheticLog, times


def test_every_group_runs_clean_on_a_healthy_log(healthy):
    df = healthy.dataframe()
    for name in group_names():
        results = run_group(name, df)
        assert results, name
        for metric, raw in results.items():
            severity, text, value, unit = normalise(raw)
            assert severity in (-1, 0), f"{name}/{metric}: {severity} {text}"
            assert "metric_not_implemented" not in text


def test_missing_device_is_red_everywhere_it_matters(healthy):
    # Review issue 1: removing the FR drive Talon left every tile green.
    healthy.remove_keys("Phoenix6/TalonFX-0/")
    df = healthy.dataframe()
    devices = run_group("devices", df)
    assert devices["Missing Devices"][0] == 2
    assert "FR Drive" in devices["Missing Devices"][1]
    swerve = run_group("swerve", df)
    fr = {m: r for m, r in swerve.items() if m.startswith("FR Drive") or m == "FR Min Supply Voltage"}
    assert fr and all(sev == 2 and "no data" in text for sev, text in fr.values())
    assert all(sev != 2 for m, (sev, _) in swerve.items() if m.startswith("FL"))


def test_pro_only_signal_missing_is_not_a_fault(healthy):
    df = healthy.dataframe()
    sev, text = run_group("swerve", df)["FL Steer Position Error"]
    assert sev == -1 and "Pro-licensed" in text


def test_brownout_one_sample_wide_turns_faults_red(healthy):
    set_flag(healthy, "/Fault_BridgeBrownout", 10.0, 10.2)
    faults = run_group("faults", healthy.dataframe())
    assert faults["Brownout Count"][0] == 2
    assert faults["Brownout Devices"][0] == 2
    assert "21 device(s)" in faults["Brownout Count"][1]


def test_faults_group_covers_boot_undervoltage_and_cancoders(healthy):
    set_flag(healthy, "/Fault_BootDuringEnable", 12.0, 12.5, "Phoenix6/TalonFX-23/")
    set_flag(healthy, "/Fault_Undervoltage", 14.0, 14.5, "Phoenix6/TalonFX-22/")
    set_flag(healthy, "/Fault_BadMagnet", 16.0, 16.5, "Phoenix6/CANcoder-22/")
    faults = run_group("faults", healthy.dataframe())
    assert faults["Device Restarts"][0] == 2 and "FL Drive" in faults["Device Restarts"][1]
    assert faults["Undervoltage Faults"][0] == 2 and "FL Steer" in faults["Undervoltage Faults"][1]
    assert faults["Remote Sensor Faults"][0] == 2 and "FL Encoder" in faults["Remote Sensor Faults"][1]
    assert faults["Hardware Faults"] == (0, "none")


def test_fault_metric_without_its_signal_is_not_evaluated():
    log = SyntheticLog().add("Phoenix6/TalonFX-23/Position", times(0, 5, 50), np.zeros(250))
    faults = run_group("faults", log.dataframe())
    assert faults["Brownout Count"][0] == -1
    assert faults["Enabled Time"][0] == -1


def test_power_thresholds_sit_above_the_brownout_level(healthy):
    # Review issue 3: 6.5 V warning was 0.2 V above the 6.3 V roboRIO brownout.
    healthy.override("/SupplyVoltage", 10.0, 10.5, 7.5)
    power = run_group("power", healthy.dataframe())
    assert power["Bus Min Voltage"][0] == 1
    assert power["Bus Voltage Dips"][0] == 1
    healthy.override("/SupplyVoltage", 20.0, 20.5, 6.6)
    power = run_group("power", healthy.dataframe())
    assert power["Bus Min Voltage"][0] == 2
    assert power["Bus Voltage Dips"][0] == 2
    assert power["Bus Low Voltage Time"][0] >= 1


def test_power_with_no_motor_controllers_is_red():
    log = SyntheticLog().add("Phoenix6/Pigeon2-0/Yaw", times(0, 5, 50), np.zeros(250))
    power = run_group("power", log.dataframe())
    assert power["Bus Min Voltage"] == (2, "no data: no motor controller in log")


@pytest.mark.parametrize("log_type", ["TalonFXS", "TalonFX"])
def test_hood_metrics_work_for_either_key_prefix(log_type):
    # Review issue 2: hoods are TalonFXS but were looked up as TalonFX only.
    log = healthy_log()
    if log_type == "TalonFX":
        samples = [(t, k.replace("TalonFXS-", "TalonFX-"), v) for t, k, v in log._samples]
        types = {k.replace("TalonFXS-", "TalonFX-"): v for k, v in log._types.items()}
        log._samples, log._types = samples, types
    df = log.dataframe()
    hood = run_group("hood", df)
    assert hood["Left Hood Max Current"] == (0, "8.0 A")
    assert hood["Right Hood Avg Current"][0] == 0
    assert run_group("devices", df)["Missing Devices"][0] == 0


def test_duplicate_timestamps_no_longer_break_avg_current(healthy):
    # Review issue 6: this raised and discarded the whole group.
    ts = times(5.0, 5.2, 50)
    healthy.add("Phoenix6/TalonFX-23/StatorCurrent", ts, [9.0] * len(ts))
    healthy.add("Phoenix6/TalonFX-23/MotorVoltage", ts, [6.0] * len(ts))
    swerve = run_group("swerve", healthy.dataframe())
    assert swerve["FL Drive Avg Current"][0] == 0


def test_max_current_window_is_time_based():
    # 0.5 s of 100 A on the FL drive, StatorCurrent logged at only 4 Hz.
    log = healthy_log()
    log.remove_keys("Phoenix6/TalonFX-23/StatorCurrent")
    ts = times(0, 30, 4)
    log.add("Phoenix6/TalonFX-23/StatorCurrent", ts, np.where((ts >= 10e6) & (ts < 10.5e6), 100.0, 8.0))
    sev, text = run_group("swerve", log.dataframe())["FL Drive Max Current"]
    assert text == "100.0 A"      # the 50-sample window reported about 11.7 A here


def test_odometry_excludes_pose_resets_and_uses_real_time():
    ts = times(0, 10, 100)                       # 100 Hz, not the 250 Hz the old code assumed
    x = np.arange(len(ts)) * 0.02                # 2 m/s
    x[500:] += 5.0                               # vision correction: 5 m jump
    poses = [[xi, 0.0, 0.0] for xi in x]
    log = SyntheticLog().add("DriveState/Pose", ts, poses, "double[]")
    periods = np.full(len(ts), 0.004)
    periods[100] = 0.050                         # one hiccup
    log.add("DriveState/OdometryPeriod", ts, periods)
    odo = run_group("odometry", log.dataframe())
    assert odo["Total Distance"][1].startswith("20.0 m") and "1 pose reset" in odo["Total Distance"][1]
    assert odo["Max Robot Speed"][1] == "2.00 m/s"
    assert odo["Odo Update Rate"][0] == 0 and "1 stall(s)" in odo["Odo Update Rate"][1]
