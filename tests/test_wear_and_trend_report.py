import datetime
import json

import numpy as np
import pytest

from analysis.results import normalise
from config.device_map import MOTOR_DEVICES
from conftest import healthy_log, run_group
from wpilog_writer import times


def _log_with_battery(r_battery=0.018, bad_connector_id=None, r_connector=0.030):
    """Supply current that varies, a battery with a known internal resistance, and
    optionally one controller behind an extra series resistance."""
    log = healthy_log()
    fast = times(0, 30, 50)
    enabled = (fast >= 2e6) & (fast < 28e6)
    per_device = np.where(enabled, 5 + 10 * np.abs(np.sin(fast / 1e6 * 1.3)), 0.0)
    total = per_device * len(MOTOR_DEVICES)
    for d in MOTOR_DEVICES:
        prefix = f"Phoenix6/{d.log_types[0]}-{d.can_id}/"
        log.remove_keys(prefix + "SupplyCurrent")
        log.remove_keys(prefix + "SupplyVoltage")
        log.add(prefix + "SupplyCurrent", fast, per_device)
        extra = r_connector if d.can_id == bad_connector_id else 0.0
        log.add(prefix + "SupplyVoltage", fast, 12.8 - r_battery * total - extra * per_device)
    return log


def test_wear_features_recover_known_resistances():
    wear = {k: normalise(v) for k, v in run_group("wear", _log_with_battery(bad_connector_id=23).dataframe()).items()}
    assert wear["Battery Internal Resistance"].value == pytest.approx(18.0, abs=0.2)
    assert wear["Battery Internal Resistance"].unit == "mOhm"
    assert wear["Battery Open-Circuit Voltage"].value == pytest.approx(12.8, abs=0.02)
    assert wear["FL Drive Branch Resistance"].value == pytest.approx(30.0, abs=0.5)
    assert abs(wear["FR Drive Branch Resistance"].value) < 0.5
    assert all(r.severity == 0 for r in wear.values())


def test_wear_features_refuse_thin_data(healthy):
    # Constant current: no slope to fit.  "Learning", not a made-up number.
    wear = {k: normalise(v) for k, v in run_group("wear", healthy.dataframe()).items()}
    assert wear["Battery Internal Resistance"].severity == -1
    assert wear["Battery Internal Resistance"].value is None


def test_wear_reports_a_missing_device_as_red(healthy):
    healthy.remove_keys("Phoenix6/TalonFX-0/")
    wear = run_group("wear", healthy.dataframe())
    assert wear["FR Drive Branch Resistance"][0] == 2
    assert wear["FR Drive Current per Speed"][0] == 2


# ── trend_report ─────────────────────────────────────────────────────────────
def _rows(values, metric="Battery Internal Resistance", group="wear", unit="mOhm"):
    t0 = datetime.datetime(2026, 4, 11, 9, 0, 0)
    return [
        (group, metric, f"MNMI2_Q{i + 1}_kachow_2026-04-11_{9 + i:02d}-00-00.wpilog",
         t0 + datetime.timedelta(hours=i), v, unit)
        for i, v in enumerate(values)
    ]


def test_trend_report_flags_a_battery_going_bad():
    import trend_report

    stable = [18.0, 18.3, 17.8, 18.1, 17.9, 18.2, 18.0, 18.4]
    rows = _rows(stable + [26.0]) + _rows(stable + [18.1], metric="Battery Open-Circuit Voltage", unit="V")
    results = {r["metric"]: r for r in trend_report.evaluate_all(trend_report.build_series(rows))}
    bad = results["Battery Internal Resistance"]
    assert bad["state"] == "critical" and bad["latest"] == 26.0 and bad["sessions"] == 9
    assert bad["session"].startswith("MNMI2_Q9_")
    assert results["Battery Open-Circuit Voltage"]["state"] == "ok"


def test_trend_report_folds_segment_files_and_orders_by_log_time():
    import trend_report

    t = datetime.datetime(2026, 4, 11, 10, 0, 0)
    rows = [
        ("wear", "m", "b_2026-04-11_10-00-00.wpilog", t + datetime.timedelta(hours=1), 2.0, None),
        ("wear", "m", "a_2026-04-11_09-00-00.2.wpilog", t, 3.0, None),
        ("wear", "m", "a_2026-04-11_09-00-00.wpilog", t, 1.0, None),
        ("wear", "m", "c_2026-04-11_11-00-00.wpilog", t + datetime.timedelta(hours=2), None, None),
    ]
    series = trend_report.build_series(rows)[("wear", "m")]
    assert [(s, v) for s, v, _ in series] == [
        ("a_2026-04-11_09-00-00.wpilog", 2.0), ("b_2026-04-11_10-00-00.wpilog", 2.0),
    ]


def test_trend_report_cli_reads_the_database(capsys):
    pytest.importorskip("sqlalchemy")
    import sqlalchemy
    from sqlalchemy.orm import Session
    from db.engine import engine
    from db.metric import Metric
    import trend_report

    stable = [18.0, 18.3, 17.8, 18.1, 17.9, 18.2, 18.0, 18.4, 26.0]
    with Session(engine) as sess:
        sess.execute(sqlalchemy.delete(Metric))
        for group, metric, file_name, ts, value, unit in _rows(stable):
            sess.add(Metric(file_hash=b"h", metric_hash=b"m", file_name=file_name, group=group, metric=metric,
                            value=f"{value} {unit}", value_num=value, unit=unit, stoplight=0,
                            log_timestamp=ts, event_key="MNMI2", match_info="Q1"))
        sess.commit()
    assert trend_report.main(["--group", "wear", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [(r["metric"], r["state"]) for r in out] == [("Battery Internal Resistance", "critical")]
    assert trend_report.main(["--event", "NOPE"]) == 0
    assert "No numeric metric rows found." in capsys.readouterr().out
    with Session(engine) as sess:
        sess.execute(sqlalchemy.delete(Metric))
        sess.commit()
