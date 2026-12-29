# AGENTS.md - Robot Telemetry AI Contributor Playbook

Last updated: 2026-12-28
Repository: FRC4607/Robot-Telemetry
Primary development branch: 2026-wip

This file is the execution playbook for coding agents working in this repo.
It is intentionally prescriptive.

## 1) Mission

Keep the telemetry pipeline correct, fast, and operationally predictable.

System flow:
1. Receive Phoenix6 .hoot files in input-logs/
2. Upload path A: pit-logfiles-retriever-app pulls from RoboRIO and forwards to upload API
3. Upload path B: upload_server.py accepts .hoot uploads to input-logs/
4. Convert .hoot to .wpilog using owlet (atomically, via a temp directory)
5. Evaluate metric groups in groups/; detectors in analysis/detectors.py produce events
6. Write stoplight metrics (text plus numeric value) to PostgreSQL metrics, and events to PostgreSQL events
7. Stream raw numeric and boolean signals to InfluxDB robot_telemetry
8. Power Grafana dashboards
9. trend_report.py compares the newest session with history (read-only)

## 2) Non-Negotiable Rules

1. Make minimal, localized changes.
2. Do not rename metric names unless explicitly requested.
3. Keep threshold logic config-driven via config/metric_thresholds.json.
4. Validate behavior after edits with concrete checks, not only static reads. Run `pytest` (see Section 5.0).
5. For destructive actions, enumerate targets before deletion.
6. Keep AGENTS.md current whenever architecture, workflow, ownership, or operational commands change.
7. After any logic change, perform an AGENTS.md consistency pass before considering work complete.

## 3) Current Behavior That Must Be Preserved

### 3.1 rio filtering and archiving

rio-only logs are handled in three stages in run.py:
1. initial_scan (startup): rio .hoot files are moved out of input-logs/ before any processing
2. _process_hoot_directory (watch mode): rio .hoot files are moved out when detected during runtime uploads
3. Analysis-time safety skip in analyze_log: additional protection layer that skips any rio file found in archive/logs/

Where they go is set by the RIO_HOOT_ACTION environment variable:
- archive (default): moved to archive/robot-logs/rio/, kept for when rio-bus ingest exists
- delete: removed, which was the behaviour before December 2026

Expected result: files containing _rio_ do not stay in input-logs/, do not produce metrics, and are never
converted. Detection covers both patterns: names containing _rio_ and names starting with rio_. Every move or
delete is logged. With the default, archive/robot-logs/rio/ grows and needs the same housekeeping as the rest of
the hoot archive.

### 3.2 Reprocessing model

Startup scans both:
1. input-logs/ for .hoot directories
2. archive/logs/ for .wpilog files

If DB rows are removed but files remain on disk, files can be processed again.
DB cleanup and filesystem cleanup are separate concerns.

A group is recomputed for a file when no row exists with that file's hash and the group's current hash.
The group hash (metrics.metric_hash) covers the group file AND the shared analysis files listed in
run.SHARED_ANALYSIS_FILES (config/metric_thresholds.json, config/device_map.py, metric_cache.py,
analysis/*.py, wpilog/*.py). Editing a threshold therefore recomputes stored metrics. Hashes are taken once at
startup, so edits take effect on the next service restart.

Writes replace: db/store.replace_group_results deletes every earlier row for the same (file_name, group) from
metrics and events before inserting. Do not go back to append-only writes; the dashboards select by file name
and would double-count.

### 3.3 Group parallelism

Metric groups run concurrently in analyze_log using ThreadPoolExecutor.
Worker cap:
MAX_METRIC_WORKERS = min(os.cpu_count() or 4, 12)

Single-group workloads use a direct execution fast path.

### 3.4 Upload rejection preservation

If upload_server.py rejects a .hoot during owlet content validation, the file is preserved:
1. Moved to archive/robot-logs/
2. Renamed with suffix _rejected-processing before .hoot
3. Input upload directory is cleaned up when left empty

Expected result: un-processable uploads are retained for debugging instead of being lost.

### 3.5 Atomic conversion and failed conversions

logfiles.convert_hoot runs owlet into a temp directory under archive/logs/ (.convert-<name>-*) and moves the
outputs into place with os.replace only after owlet exits 0. Every output is analysed, including .N.wpilog
segment files. Stale temp directories are removed at startup.

A hoot that fails conversion is moved to archive/robot-logs/ with the suffix _failed-conversion before .hoot.
It is not retried on restart. To retry one, move it back into input-logs/ without the suffix.
Each hoot is archived as soon as its own conversion succeeds; one bad file no longer holds back its siblings.

### 3.6 Stoplight values

- 2 critical, 1 warning, 0 ok
- -1 not evaluated: the input signal is not in this log (for example a Pro-only signal). Neutral, but counted
  on the Match Stoplight "Not Evaluated / Errors" tile.
- -2 metric error: the metric function raised. Written by run.evaluate_group, never returned by a group. The
  other metrics of the group are still stored.

A device in the manifest (config/device_map.EXPECTED_DEVICES) with no data at all in a log is a fault: metrics
that need it return 2 with "no data: <device> absent from log" (analysis/common.missing). Never return -1 for
a missing manifest device.

### 3.7 Schema changes go through Alembic

db/metric.py calls create_all() at import, which creates missing tables but never adds columns. run.py checks
the schema at startup (db/store.schema_problems) and exits with instructions when it is behind. After pulling
a change that touches db/metric.py, run `alembic upgrade head` before starting the service.

## 4) Required Preflight Before Any Code Edit

1. Read run.py and at least one impacted group module.
2. Read config/metric_thresholds.py and config/metric_thresholds.json if any stoplight logic is touched.
3. Identify whether change affects PostgreSQL, InfluxDB, or both.
4. Confirm whether dashboard regeneration is required.

Do not start editing until these checks are complete.

## 5) Required Post-Edit Validation

Choose the smallest relevant validation set, but always run at least one runtime check.

### 5.0 Automated tests

```bash
pip install -r requirements-dev.txt
pytest
```

The suite builds synthetic WPILOG files (tests/wpilog_writer.py, fixtures in tests/conftest.py) and needs no
robot logs, InfluxDB or Grafana. Database tests use a temporary SQLite file; set TEST_DB_URL to run them
against a scratch PostgreSQL database instead (its metrics and events tables are emptied). owlet is replaced
by a shell script in the pipeline tests. Add a test with every detector or pipeline change.

Synthetic logs prove the logic, not the assumptions about real hoot exports. Section 16 lists what still needs
a real log.

### 5.1 Runtime/service checks

1. Tail service logs and verify expected behavior appears in logs.
2. Confirm no new traceback is emitted during the changed code path.

### 5.2 Data checks

If metrics path changed:
1. Verify new rows are written to PostgreSQL metrics.
2. Verify stoplight severities and messages match intended thresholds.

If Influx path changed:
1. Verify robot_telemetry points are written.
2. Verify _upload_tracking dedupe records are correct.

If dashboard path changed:
1. Regenerate dashboards.
2. Verify variable behavior and table fields (including Level labels).

### 5.3 AGENTS.md consistency check (mandatory)

After any logic/behavioral change, verify AGENTS.md still matches reality.

Minimum checks:
1. Confirm impacted files/features are represented in Sections 1, 3, and 7.
2. Confirm operator commands in Section 11 still work for changed workflows.
3. Update AGENTS.md in the same patch when behavior or ownership changed.
4. In the summary/PR notes, explicitly state whether AGENTS.md was reviewed and updated.

## 6) PR Checklist Template (Required)

For every PR or patch summary, include these items:

1. Scope
- What changed and what did not.

2. Risk assessment
- Potential regressions and why risk is low/medium/high.

3. Validation evidence
- Commands run.
- Key outputs observed.

4. Data impact
- Whether historical data, dedupe state, or archive files are affected.

5. Operator actions
- Any required systemctl restart, dashboard regeneration, or cleanup steps.

6. AGENTS.md sync
- Confirm AGENTS.md was reviewed after logic changes.
- List exact AGENTS.md updates made, or state why none were required.

## 7) Canonical Files and Ownership

- run.py: scan, concurrency, orchestration, DB writes
- logfiles.py: file-name parsing, atomic hoot conversion, rio archiving, failed-conversion quarantine
- upload_server.py: HTTP upload endpoint and upload validation for incoming .hoot logs
- pit-logfiles-retriever-app/app.py: pit-side retriever that pulls logs from RoboRIO and uploads to cloud API
- setup-ubuntu.sh: one-shot Ubuntu provisioning for PostgreSQL, InfluxDB, Grafana, services, dashboards
- groups/*.py: metric definitions and returned severity/result strings
- groups/faults.py, groups/devices.py, groups/power.py: stoplight summaries of detector events
- groups/wear.py: numeric trend features (severity 0, value in metrics.value_num)
- analysis/detectors.py: instant-fault detectors returning Event objects
- analysis/signals.py: time-window, flag-interval, enable-state and resampling helpers
- analysis/common.py: missing-data result, motor key resolution, window settings
- analysis/results.py: metric return normalisation and numeric value extraction
- analysis/trend.py: robust z, Theil-Sen, Mann-Kendall
- trend_report.py: read-only trend report over metrics.value_num
- config/device_map.py: CAN ID mapping helpers and EXPECTED_DEVICES, the device manifest
- config/metric_thresholds.json: canonical threshold and message values
- config/metric_thresholds.py: threshold load helpers and severity comparison helpers
- metric_cache.py: thread-safe per-log key index and cached series (sorted, unique timestamps)
- db/metric.py: PostgreSQL schema models for the metrics and events tables
- db/store.py: replace-on-write and schema check
- db/influxdb_writer.py: raw stream writer and file dedupe tracking
- generate_dashboards.py: dashboard build/upload behavior
- reset-databases.sh: destructive DB cleanup
- tests/: pytest suite on synthetic logs

## 8) Metric and Message Conventions

1. Prefer get_threshold(path, default) over hardcoded constants.
2. Prefer high_is_bad / low_is_bad helper usage for consistency.
3. Keep result messages explicit and operator-readable.
4. Windows are seconds, never sample counts: use analysis.signals.time_rolling / smoothed_max / smoothed_min
   with shared.current_window_s and shared.voltage_window_s.
5. When an input series is empty, return analysis.common.missing(df, key).
6. A metric returns (severity, text), or (severity, text, value, unit) to state its number explicitly. With
   the two-value form the number is read from the start of the text ("42.3 A", "avg 1.20 deg, ...").
7. Faults are judged by event (a flag becoming set), not by percent of samples. Per-flag severity is in
   faults.flag_severity. Flags in faults.warning_when_disabled are capped at warning when the whole event
   lies in disabled time.
8. A group that owns detectors exposes defineEvents() returning a function df -> list of
   analysis.detectors.Event; run.py stores them in the events table.
9. Hood keys go through analysis.common.motor_key(df, id, signal), which resolves TalonFXS vs TalonFX.
10. Current semantic convention:
- avg_current and max_current usually refer to stator current.
- power.max_total_current refers to summed supply current.
- faults.log_duration_s flags short captured logs that may indicate restart/reboot/partial recording.
- power metrics use the median SupplyVoltage of all motor controllers, not the first controller with data.

## 9) InfluxDB Dedupe Requirements

influxdb_writer uses:
1. robot_telemetry measurement for raw points (double, int64, float and boolean entries; booleans as 0/1;
   NaN and infinity are skipped)
2. _upload_tracking measurement for uploaded-file state

If deleting raw file data in Influx, delete matching _upload_tracking entries for the same file tags, or is_file_uploaded can produce stale skips.

## 10) Dashboard Guardrails

generate_dashboards.py currently assumes:
1. Match Stoplight excludes rio files in variable queries using both patterns: _rio_ and rio_ prefix
2. Event, Match, and Log Session default to an internal latest sentinel while displaying the real latest value text and still listing all historical options for manual selection; the latest event resolver ignores off-field, and Log Session aggregates segmented sibling files (.wpilog, .2.wpilog, .3.wpilog)
3. Match Stoplight includes a Log Duration stat computed from InfluxDB _upload_tracking min_time_us/max_time_us across segmented sibling files
4. Table uses Level text label for severity, including Not evaluated (-1) and Error (-2)
5. Periodic refresh is enabled for live operation
6. The "Not Evaluated / Errors" tile counts stoplight < 0; Subsystem Health treats -2 as yellow
7. The Events table reads the events table for the selected session
8. Per-group tables are generated from the files in groups/
9. Hood panels match device_type TalonFXS or TalonFX

When changing metric names, group names, schema fields, or datasource UIDs, regenerate and re-upload dashboards.

## 11) Standard Operator Commands

Pit retriever app:

```bash
cd pit-logfiles-retriever-app
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Upload server:

```bash
source bin/activate
python3 upload_server.py --host 0.0.0.0 --port 8080
```

Upload server settings (in .env): UPLOAD_TOKEN makes POST /api/upload require the token in an X-Upload-Token
header; the pit app must be started with the same UPLOAD_TOKEN in its environment. Uploads are refused with
503 when the owlet binary is missing, unless UPLOAD_ALLOW_UNVALIDATED=1.

Tests:

```bash
source bin/activate
pip install -r requirements-dev.txt
pytest
```

Database migration (after any change to db/metric.py, before restarting the service):

```bash
source bin/activate
alembic upgrade head
```

Trend report:

```bash
source bin/activate
python3 trend_report.py            # newest session vs history, warnings and criticals only
python3 trend_report.py --all --group wear power
```

Manual run:

```bash
source bin/activate
python3 run.py
```

Fresh VM setup script:

```bash
sudo ./setup-ubuntu.sh
```

Service operations:

```bash
systemctl status robot-telemetry
journalctl -u robot-telemetry -f
systemctl restart robot-telemetry
```

Destructive reset:

```bash
sudo ./reset-databases.sh
```

After a reset, remove stale old-year and _rio_ files from input-logs/ and archive/ if you do not want them reprocessed.

## 12) Common Failure Modes

1. parse_args side effects from import order around run.py setup.
2. Reprocessing surprises when DB is cleaned but files remain on disk.
3. Thread safety bugs from mutating DataFrame attrs caches.
4. owlet conversion failures on old hoot versions. The file ends up in archive/robot-logs/ as
   *_failed-conversion.hoot.
5. Hood signal prefix mismatch (TalonFX vs TalonFXS). Handled by candidate log types in the device manifest;
   which prefix real logs use is still unconfirmed.
6. Service exits at startup with "Database schema is older than this code": run alembic upgrade head.
7. Every archived log is re-analysed after an edit to a threshold or shared analysis file. Expected; it can
   take a while with a large archive.
8. A new device on the robot that is not in EXPECTED_DEVICES is not checked for presence; a removed device
   that is still listed shows red "no data" on every log.

## 13) Quick Health Check Sequence

1. Confirm service health in logs.
2. Confirm no stale _rio_ or old-year files in watched/archive trees.
3. Confirm PostgreSQL metrics writes for recent files.
4. Confirm Influx raw writes and upload tracking writes.
5. Confirm Match Stoplight resolves to latest valid non-rio file.

## 14) Coverage Snapshot

Active 2026 groups:
- swerve
- intake_arm
- intake_wheels
- indexer
- chamber
- turret
- flywheel
- hood
- imu
- power
- faults
- odometry
- devices
- wear

Historical 2023 group code has been removed from this repository.

## 15) Reference Context

For broad project history and robot context, see AGENT_ONBOARDING.md.
For day-to-day coding behavior and acceptance criteria, use this file.

## 16) Not Yet Verified on Real Logs

Everything added in December 2026 was tested on synthetic WPILOG files. These points depend on how real hoot
files export and need a real log before they are relied on:

1. Whether owlet exits non-zero for a hoot cut off by power loss (decides whether those logs reach analysis).
2. The timebase of owlet WPILOG timestamps (decides whether InfluxDB wall-clock times are right).
3. The key prefix for TalonFXS devices, and whether fault signals export as boolean or integer (both are
   handled).
4. Whether RobotEnable exports as a number (1 = enabled) or as the enum name (both are handled).
5. Whether hoot logs record every received status frame. The frame-gap detector assumes they do.
6. Real sample rates of StatorCurrent and SupplyVoltage, which decide how the 0.2 s and 0.1 s windows behave.
7. Whether .N.wpilog segment files come from owlet (they are picked up if they appear next to the output).
8. Whether all logs are Pro-licensed, so that ClosedLoopError and DeviceTemp are always present.
9. Thresholds under devices.*, faults.stall, power.low_voltage and wear.* are starting values.
