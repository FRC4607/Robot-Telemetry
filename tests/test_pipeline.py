"""run.py end to end against a throwaway SQLite database.

InfluxDB is stubbed out (reported as already uploaded) and owlet is replaced
by a shell script that copies a prepared synthetic WPILOG.
"""

import os
import shutil
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("watchdog")
pytest.importorskip("influxdb_client")

import sqlalchemy  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from conftest import REPO_ROOT, healthy_log, set_flag  # noqa: E402

LOG_NAME = "MNMI2_Q62_kachow_2026-04-11_14-29-13"


@pytest.fixture(scope="module")
def run():
    saved_argv = sys.argv[:]
    import run as run_module
    sys.argv = saved_argv
    return run_module


@pytest.fixture
def env(run, tmp_path, monkeypatch):
    """Point run.py at temp directories, stub InfluxDB, empty the tables."""
    dirs = {}
    for attr, sub in [("INPUT_DIR", "input-logs"), ("LOGS_DIR", "archive/logs"),
                      ("METRICS_DIR", "archive/metrics"), ("HOOT_ARCHIVE", "archive/robot-logs")]:
        path = tmp_path / sub
        path.mkdir(parents=True)
        monkeypatch.setattr(run, attr, str(path))
        dirs[attr] = path
    monkeypatch.setattr(run, "is_file_uploaded", lambda name: True)
    monkeypatch.setattr(run, "stream_raw_data", lambda *a, **k: 0)
    with Session(run.engine) as sess:
        sess.execute(sqlalchemy.delete(run.Metric))
        sess.execute(sqlalchemy.delete(run.EventRow))
        sess.commit()
    return SimpleNamespace(run=run, groups=run.load_groups(), tmp=tmp_path, **dirs)


def _rows(run, model=None):
    with Session(run.engine) as sess:
        return sess.scalars(sqlalchemy.select(model or run.Metric)).all()


def _write_log(env, log=None, name=LOG_NAME):
    path = env.LOGS_DIR / f"{name}.wpilog"
    (log or healthy_log(duration_s=12.0)).write(path)
    return str(path)


def test_schema_is_current(run):
    assert run.schema_problems(run.engine) == []


def test_analyze_writes_metrics_numbers_and_events(env):
    log = healthy_log(duration_s=12.0)
    set_flag(log, "/Fault_BridgeBrownout", 5.0, 5.2, "Phoenix6/TalonFX-23/")
    path = _write_log(env, log)
    written = env.run.analyze_log(path, env.groups)
    rows = _rows(env.run)
    assert written == len(rows) > 90
    by_name = {(r.group, r.metric): r for r in rows}
    brownout = by_name[("faults", "Brownout Count")]
    assert brownout.stoplight == 2 and brownout.value_num == 1.0
    voltage = by_name[("power", "Bus Starting Voltage")]
    assert voltage.value_num == pytest.approx(12.6) and voltage.unit == "V"
    assert (voltage.event_key, voltage.match_info) == ("MNMI2", "Q62")
    events = _rows(env.run, env.run.EventRow)
    assert [(e.group, e.type, e.device, e.device_name, e.severity) for e in events] == [
        ("faults", "fault:BridgeBrownout", "TalonFX-23", "FL Drive", 2)
    ]
    assert events[0].start_us == 5_000_000


def test_second_run_is_skipped_and_rerun_replaces_instead_of_appending(env):
    # Review issue 4: after a group file changed, new rows were added and the
    # old ones stayed, so counts doubled and a fixed false red stayed red.
    path = _write_log(env)
    first = env.run.analyze_log(path, env.groups)
    assert env.run.analyze_log(path, env.groups) == 0
    for group in env.groups:                       # simulate edited groups / thresholds
        group.hash = bytes(reversed(group.hash))
    assert env.run.analyze_log(path, env.groups) == first
    rows = _rows(env.run)
    assert len(rows) == first
    assert {r.metric_hash for r in rows} == {g.hash for g in env.groups}


def test_threshold_file_is_part_of_the_group_hash(env, tmp_path):
    # Review issue 5: editing metric_thresholds.json recomputed nothing.
    group_file = os.path.join(REPO_ROOT, "groups", "power.py")
    assert env.run.group_fingerprint(group_file, b"a" * 16) != env.run.group_fingerprint(group_file, b"b" * 16)
    assert os.path.join("config", "metric_thresholds.json") in env.run.SHARED_ANALYSIS_FILES
    assert all(os.path.exists(os.path.join(REPO_ROOT, f)) for f in env.run.SHARED_ANALYSIS_FILES)


def test_one_failing_metric_does_not_discard_its_group(env):
    # Review issue 6.
    def boom(df):
        raise ValueError("cannot reindex on an axis with duplicate labels")

    module = SimpleNamespace(defineMetrics=lambda: {"Good": lambda df: (0, "1.0 A"), "Bad": boom})
    group = env.run.GroupInfo(name="fake", hash=b"f" * 16, module=module)
    path = _write_log(env)
    assert env.run.analyze_log(path, [group]) == 2
    rows = {r.metric: r for r in _rows(env.run)}
    assert rows["Good"].stoplight == 0 and rows["Good"].value_num == 1.0
    assert rows["Bad"].stoplight == -2 and rows["Bad"].value.startswith("error: ValueError")
    # The failure is stored, so the file is not parsed again on every restart.
    assert env.run.analyze_log(path, [group]) == 0


def _fake_owlet(env, source_wpilog):
    script = env.tmp / "owlet"
    script.write_text(
        "#!/bin/sh\n"
        'case "$(basename "$1")" in *_bad_*) echo "Could not read to end of input file" >&2; exit 1;; esac\n'
        f'cp "{source_wpilog}" "$2"\n'
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


def test_hoot_directory_good_bad_and_rio_files(env, monkeypatch):
    source = env.tmp / "source.wpilog"
    healthy_log(duration_s=12.0).write(source)
    monkeypatch.setattr(env.run, "OWLET_BIN", _fake_owlet(env, source))
    upload = env.INPUT_DIR / "upload1"
    upload.mkdir()
    good = upload / f"{LOG_NAME}.hoot"
    bad = upload / "MNMI2_Q63_bad_2026-04-11_15-00-00.hoot"
    rio = upload / "MNMI2_Q62_rio_2026-04-11_14-29-13.hoot"
    for f in (good, bad, rio):
        f.write_bytes(b"hoot")

    written = env.run.process_hoot_directory(str(upload), env.groups)

    assert written > 90
    assert not upload.exists()                                   # nothing left to retry
    assert os.listdir(env.LOGS_DIR) == [f"{LOG_NAME}.wpilog"]
    archived = sorted(os.listdir(env.HOOT_ARCHIVE))
    assert archived == [
        f"{LOG_NAME}.hoot",
        "MNMI2_Q63_bad_2026-04-11_15-00-00_failed-conversion.hoot",   # issue 20: kept, not retried
        "rio",
    ]
    assert os.listdir(env.HOOT_ARCHIVE / "rio") == [rio.name]   # issue 19: archived, not deleted
    assert {r.file_name for r in _rows(env.run)} == {f"{LOG_NAME}.wpilog"}


def test_rio_delete_mode_keeps_the_old_behaviour(env, monkeypatch):
    monkeypatch.setattr(env.run, "RIO_HOOT_ACTION", "delete")
    rio = env.INPUT_DIR / "rio_2026-04-11_14-29-13.hoot"
    rio.write_bytes(b"hoot")
    env.run.handle_rio_hoot(str(rio))
    assert not rio.exists() and os.listdir(env.HOOT_ARCHIVE) == []


@pytest.mark.parametrize("precreate", [False, True])
def test_alembic_upgrade_and_downgrade(tmp_path, precreate):
    pytest.importorskip("alembic")
    db = tmp_path / "migrate.sqlite"
    url = f"sqlite:///{db}"
    env_vars = dict(os.environ, RUN_DB_URL=url)
    env_vars.pop("DB_PASSWORD", None)

    def alembic(*args):
        result = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=REPO_ROOT,
                                env=env_vars, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        return result

    alembic("upgrade", "f59f1ff85c3e")                 # the schema main has today
    engine = sqlalchemy.create_engine(url)
    if precreate:
        # The service was started on the new code before the migration ran:
        # create_all() has already made the events table.
        with engine.begin() as conn:
            conn.execute(sqlalchemy.text("CREATE TABLE events (id INTEGER PRIMARY KEY)"))
    with engine.begin() as conn:
        conn.execute(sqlalchemy.text(
            "INSERT INTO metrics (file_hash, metric_hash, file_name, \"group\", metric, value, stoplight) "
            "VALUES (x'00', x'00', 'old.wpilog', 'power', 'Bus Min Voltage', '6.40 V', 1)"))
    alembic("upgrade", "head")
    inspector = sqlalchemy.inspect(engine)
    assert {"value_num", "unit"} <= {c["name"] for c in inspector.get_columns("metrics")}
    assert inspector.has_table("events")
    with engine.connect() as conn:                     # existing rows are untouched
        assert conn.execute(sqlalchemy.text("SELECT value, value_num FROM metrics")).all() == [("6.40 V", None)]
    if not precreate:
        alembic("downgrade", "f59f1ff85c3e")
        inspector = sqlalchemy.inspect(sqlalchemy.create_engine(url))
        assert not inspector.has_table("events")
        assert "value_num" not in {c["name"] for c in inspector.get_columns("metrics")}
