#!/usr/bin/env python3
"""
Robot Telemetry Service — Power Play (FRC 4607)

Always-running service that watches input-logs/ for new hoot files,
converts them to wpilog, runs all metric groups, and writes results
to the database.

On startup, processes any pending files, then enters watch mode.
"""

import os
import sys
import glob
import shutil
import subprocess
import hashlib
import mmap
import json
import datetime
import re
import importlib
import importlib.util
import signal
import threading
import logging
import time
import warnings
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import concurrent.futures
import numpy as np

# Suppress noisy numpy warnings from correlation computations on constant data
warnings.filterwarnings("ignore", category=RuntimeWarning, module=r"numpy\.lib\._function_base_impl")

from watchdog.observers import Observer
from watchdog.events import FileSystemEvent, FileSystemEventHandler

# ── Paths ──────────────────────────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OWLET_BIN = os.path.join(BASE_DIR, "owlet-26.1.0-linuxx86-64")
INPUT_DIR = os.path.join(BASE_DIR, "input-logs")
LOGS_DIR = os.path.join(BASE_DIR, "archive", "logs")
METRICS_DIR = os.path.join(BASE_DIR, "archive", "metrics")
HOOT_ARCHIVE = os.path.join(BASE_DIR, "archive", "robot-logs")
GROUPS_DIR = os.path.join(BASE_DIR, "groups")

# What to do with rio-bus hoot files, which are not converted or analysed:
# "archive" moves them to archive/robot-logs/rio/, "delete" removes them.
RIO_HOOT_ACTION = os.environ.get("RIO_HOOT_ACTION", "archive").strip().lower()

# Files outside groups/ whose contents change metric results.  Their hash is
# mixed into every group's hash, so editing a threshold or a shared helper
# recomputes stored metrics the same way editing a group file does.
SHARED_ANALYSIS_FILES = [
    os.path.join("config", "metric_thresholds.json"),
    os.path.join("config", "metric_thresholds.py"),
    os.path.join("config", "device_map.py"),
    "metric_cache.py",
    os.path.join("analysis", "common.py"),
    os.path.join("analysis", "signals.py"),
    os.path.join("analysis", "detectors.py"),
    os.path.join("analysis", "results.py"),
    os.path.join("wpilog", "datalog.py"),
    os.path.join("wpilog", "dlutil.py"),
]

# How long to wait after the last file event before processing a directory (seconds).
SETTLE_SECONDS = 5

# Number of worker threads for parallel metric group evaluation.
MAX_METRIC_WORKERS = min(os.cpu_count() or 4, 12)

# Number of worker threads for processing multiple wpilog files concurrently.
MAX_FILE_WORKERS = 3

from keys import DB_PASSWORD  # noqa: E402 (before sys.path manipulation)
from urllib.parse import quote_plus  # noqa: E402

# ── Database URL (override with RUN_DB_URL env var) ────────────────────────────
_default_db_url = f"postgresql+psycopg2://postgres:{quote_plus(DB_PASSWORD)}@127.0.0.1:5432/stoplight"
DB_URL = os.environ.get("RUN_DB_URL", _default_db_url)

# Patch sys.argv so parse_args / db infrastructure can import cleanly.
sys.argv = [sys.argv[0], "-d", DB_URL, "-g", GROUPS_DIR, "-a", os.path.join(BASE_DIR, "archive")]
sys.path.insert(0, BASE_DIR)

# ── Logging ────────────────────────────────────────────────────────────────────
# Use an explicit handler that flushes after every record so output is visible
# immediately even when stdout/stderr are redirected to a file or pipe.
_handler = logging.StreamHandler(sys.stderr)
_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))

class _FlushHandler(logging.StreamHandler):
    def emit(self, record):
        super().emit(record)
        self.flush()

_handler = _FlushHandler(sys.stderr)
_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
logging.basicConfig(level=logging.INFO, handlers=[_handler])
log = logging.getLogger("telemetry")

# ── Imports that depend on sys.argv patching ───────────────────────────────────
from wpilog.datalog import DataLogReader       # noqa: E402
from wpilog.dlutil import WPILogToDataFrame    # noqa: E402
from db.metric import Metric, Event as EventRow  # noqa: E402
from db.store import replace_group_results, schema_problems  # noqa: E402
from analysis.common import METRIC_ERROR       # noqa: E402
from analysis.results import MetricResult, normalise  # noqa: E402
from config.device_map import device_name      # noqa: E402
from metric_cache import get_keys_cached, get_raw_cached  # noqa: E402
import logfiles                                # noqa: E402
from logfiles import is_rio_filename, get_info_from_log_name  # noqa: E402,F401
from db.engine import engine                   # noqa: E402
from db.influxdb_writer import is_file_uploaded, write_raw_data, stream_raw_data  # noqa: E402
from sqlalchemy.orm import Session             # noqa: E402
from sqlalchemy import Select                  # noqa: E402

# ── Ensure directories exist ──────────────────────────────────────────────────
for _d in [INPUT_DIR, LOGS_DIR, METRICS_DIR, HOOT_ARCHIVE]:
    os.makedirs(_d, exist_ok=True)


# ── Data Classes ───────────────────────────────────────────────────────────────
@dataclass
class GroupInfo:
    name: str = ""
    hash: bytes = bytes()
    module: object = None
    metrics: Dict[str, MetricResult] = field(default_factory=dict)
    events: list = field(default_factory=list)


# ── Metric Groups ─────────────────────────────────────────────────────────────
def shared_fingerprint() -> bytes:
    """MD5 over the shared analysis files (thresholds, device map, helpers)."""
    digest = hashlib.md5()
    for rel in SHARED_ANALYSIS_FILES:
        path = os.path.join(BASE_DIR, rel)
        digest.update(rel.encode())
        with open(path, "rb") as f:
            digest.update(f.read())
    return digest.digest()


def group_fingerprint(group_path: str, shared: bytes) -> bytes:
    """Hash stored with each metric row: the group file plus the shared analysis files."""
    digest = hashlib.md5(shared)
    with open(group_path, "rb") as f:
        digest.update(f.read())
    return digest.digest()


def load_groups() -> List[GroupInfo]:
    """Import every .py file in the groups directory as a metric group.

    Hashes are taken once here, at the same moment the code and thresholds
    are loaded, so a stored hash always describes the code that produced the
    row.  Edits made while the service runs take effect, and are recomputed,
    on the next restart.
    """
    groups = []
    shared = shared_fingerprint()
    for fname in sorted(os.listdir(GROUPS_DIR)):
        if not fname.endswith(".py") or fname.startswith("_"):
            continue
        modname = fname[:-3]
        fpath = os.path.join(GROUPS_DIR, fname)
        spec = importlib.util.spec_from_file_location(modname, fpath)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[modname] = mod
        try:
            spec.loader.exec_module(mod)
        except Exception as e:
            log.error("Failed to import group %s: %s", fname, e)
            sys.exit(1)
        groups.append(GroupInfo(name=modname, hash=group_fingerprint(fpath, shared), module=mod))
    return groups


# ── Hoot Conversion ───────────────────────────────────────────────────────────
def convert_hoot(hoot_path: str) -> List[str]:
    """Convert a single .hoot → .wpilog.  Returns all output paths, [] on failure.

    See logfiles.convert_hoot: conversion is atomic, and segment files owlet
    writes next to the requested output are returned too.
    """
    return logfiles.convert_hoot(OWLET_BIN, hoot_path, LOGS_DIR)


def handle_rio_hoot(path: str) -> None:
    """rio-bus hoots are never converted or analysed; archive (default) or delete them."""
    name = os.path.basename(path)
    try:
        if RIO_HOOT_ACTION == "delete":
            os.remove(path)
            log.info("  Deleted rio hoot file: %s", name)
        else:
            dest = logfiles.archive_rio_hoot(path, HOOT_ARCHIVE)
            log.info("  Archived rio hoot file: %s → %s", name, os.path.relpath(dest, BASE_DIR))
    except OSError as e:
        log.warning("  Failed to %s rio file %s: %s", RIO_HOOT_ACTION, name, e)


def archive_hoot(hoot: str) -> None:
    """Move a converted hoot to archive/robot-logs/."""
    if not os.path.exists(hoot):
        return
    dest = os.path.join(HOOT_ARCHIVE, os.path.basename(hoot))
    if not os.path.exists(dest):
        shutil.move(hoot, dest)
    else:
        os.remove(hoot)


# Guard against concurrent processing of the same directory/file.
_active_paths: set = set()
_active_paths_lock = threading.Lock()


def process_hoot_directory(hoot_dir: str, groups: List[GroupInfo]) -> int:
    """Convert all hoots in a directory, run metrics, and archive the originals."""
    with _active_paths_lock:
        if hoot_dir in _active_paths:
            return 0
        _active_paths.add(hoot_dir)
    try:
        return _process_hoot_directory(hoot_dir, groups)
    finally:
        with _active_paths_lock:
            _active_paths.discard(hoot_dir)


def _process_hoot_directory(hoot_dir: str, groups: List[GroupInfo]) -> int:
    dirname = os.path.basename(hoot_dir)
    hoot_files = sorted(glob.glob(os.path.join(hoot_dir, "*.hoot")))
    if not hoot_files:
        return 0

    # rio-only logs are not converted or analysed: move them out of the way.
    skipped = [h for h in hoot_files if is_rio_filename(h)]
    hoot_files = [h for h in hoot_files if not is_rio_filename(h)]
    for h in skipped:
        handle_rio_hoot(h)

    if not hoot_files:
        return 0

    log.info("[CONVERT] %s — %d hoot file(s) to convert", dirname, len(hoot_files))

    converted: List[str] = []
    total_metrics = 0

    # Pipeline: convert and analyze concurrently.
    # A thread pool runs analysis as soon as each conversion finishes, while
    # the main thread continues converting the next hoot file.
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_FILE_WORKERS) as pool:
        analysis_futures: List[concurrent.futures.Future] = []

        for i, hoot in enumerate(hoot_files, 1):
            hoot_name = os.path.basename(hoot)
            t0 = time.monotonic()
            outs = convert_hoot(hoot)
            elapsed = time.monotonic() - t0
            if outs:
                size_mb = sum(os.path.getsize(o) for o in outs) / (1024 * 1024)
                log.info("  [%d/%d] ✓ %s → %d file(s), %.1f MB (%.1fs)",
                         i, len(hoot_files), hoot_name, len(outs), size_mb, elapsed)

                # Submit analysis immediately — runs while next hoot converts.
                # Every output is analysed, including .N.wpilog segment files.
                for out in outs:
                    converted.append(out)
                    wname = os.path.basename(out)
                    idx = len(converted)
                    future = pool.submit(analyze_log, out, groups)
                    analysis_futures.append((idx, wname, future))
                # The wpilog is in archive/logs/, so the original can be archived now.
                archive_hoot(hoot)
            else:
                # Keep the file, but out of input-logs/: it is not retried on
                # every restart and does not hold up its siblings.
                try:
                    dest = logfiles.quarantine_failed_hoot(hoot, HOOT_ARCHIVE)
                    log.error("  [%d/%d] ✗ %s — conversion failed (%.1fs), kept as %s",
                              i, len(hoot_files), hoot_name, elapsed, os.path.relpath(dest, BASE_DIR))
                except OSError as e:
                    log.error("  [%d/%d] ✗ %s — conversion failed (%.1fs) and could not be moved: %s",
                              i, len(hoot_files), hoot_name, elapsed, e)

        # Wait for all analysis tasks to finish
        for idx, wname, future in analysis_futures:
            try:
                n = future.result()
                total_metrics += n
            except Exception:
                log.error("Analysis failed for %s", wname, exc_info=True)

    # Every hoot has been archived or quarantined by now; drop the upload directory.
    try:
        if os.path.normpath(hoot_dir) != os.path.normpath(INPUT_DIR):
            os.rmdir(hoot_dir)
    except OSError:
        pass  # dir not empty (unexpected extra files) — leave it

    return total_metrics


# ── Log Analysis ───────────────────────────────────────────────────────────────
def extract_fms_info(df) -> Tuple[str, str]:
    """Extract FMS match identification from the wpilog DataFrame.

    Returns (event_key, match_info).  If FMS data is absent or the robot
    was not connected to FMS, returns ("off-field", "off-field").
    """
    if not any(str(k).startswith("FMS/") for k in get_keys_cached(df)):
        return ("off-field", "off-field")

    event_name = ""
    match_number = 0
    match_type = "None"

    # Later samples win, as before.
    for val in get_raw_cached(df, "FMS/EventName"):
        if val:
            event_name = str(val)
    for val in get_raw_cached(df, "FMS/MatchNumber"):
        try:
            match_number = int(val)
        except (ValueError, TypeError):
            pass
    for val in get_raw_cached(df, "FMS/MatchType"):
        if val:
            match_type = str(val)

    if match_type == "None" or not event_name:
        return ("off-field", "off-field")

    prefix = {"Practice": "P", "Qualification": "Q", "Elimination": "E"}.get(
        match_type, match_type[0] if match_type else "?"
    )
    return (event_name, f"{prefix}{match_number}")


def evaluate_group(group: GroupInfo, df) -> GroupInfo:
    """Run every metric of one group on a parsed log.

    Each metric is isolated: one that raises is stored as severity -2 with
    the error text, and the rest of the group still produces results.
    Before, one exception discarded the whole group, nothing was written, and
    the file was parsed again on every restart.
    """
    metrics: Dict[str, MetricResult] = {}
    for name, fn in group.module.defineMetrics().items():
        try:
            metrics[name] = normalise(fn(df))
        except Exception as exc:
            log.error("Metric %s/%s failed", group.name, name, exc_info=True)
            metrics[name] = MetricResult(METRIC_ERROR, f"error: {type(exc).__name__}: {exc}"[:1000], None, None)

    events: list = []
    define_events = getattr(group.module, "defineEvents", None)
    if define_events is not None:
        try:
            events = list(define_events()(df))
        except Exception:
            log.error("Event detection for group %s failed", group.name, exc_info=True)
    return GroupInfo(name=group.name, hash=group.hash, module=group.module, metrics=metrics, events=events)


def analyze_log(path: str, groups: List[GroupInfo]) -> int:
    """Run all metric groups on a single .wpilog file and write results to the DB.

        Pipeline:
            1. Stream raw data to InfluxDB.
            2. Build DataFrame if metrics need computing.
            3. Evaluate metric groups in parallel using a thread pool.

        For new files, phases 1 and 2 are overlapped to reduce wall time.
    """
    filename = os.path.basename(path)

    # Skip driverstation rio-side logs; they don't contain useful device metrics.
    if is_rio_filename(filename):
        log.info("  Skipping %s (rio-only log)", filename)
        return 0

    # Fast-path: check if all groups are already computed for this filename
    # by comparing group hashes.  This avoids parsing large files needlessly.
    current_group_hashes = {group.hash for group in groups}

    with Session(engine) as sess:
        existing_hashes = set(
            row[0] for row in sess.execute(
                Select(Metric.metric_hash)
                .where(Metric.file_name == filename)
                .distinct()
            ).all()
        )
    pg_done = current_group_hashes.issubset(existing_hashes)
    influx_done = is_file_uploaded(filename)

    if pg_done and influx_done:
        log.info("  Skipping %s — already complete in PostgreSQL and InfluxDB", filename)
        return 0

    if pg_done and not influx_done:
        log.info("  Partial state %s — PostgreSQL done, InfluxDB missing", filename)
    elif influx_done and not pg_done:
        log.info("  Partial state %s — InfluxDB done, PostgreSQL missing", filename)
    else:
        log.info("  New state %s — not complete in PostgreSQL or InfluxDB", filename)

    t0 = time.monotonic()
    size_mb = os.path.getsize(path) / (1024 * 1024)
    log.info("  Analyzing %s (%.1f MB) ...", filename, size_mb)

    info = get_info_from_log_name(filename)

    # If all stoplight metrics are already in PostgreSQL, we're done
    if pg_done:
        if not influx_done:
            t_influx = time.monotonic()
            n_pts = stream_raw_data(
                path, filename,
                base_time=info["dt"],
                event_key=info.get("event") or "off-field",
                match_info=info.get("matchInfo") or "off-field",
            )
            log.info("  InfluxDB stream: %d points (%.1fs)", n_pts, time.monotonic() - t_influx)

        elapsed = time.monotonic() - t0
        log.info("  ✓ InfluxDB only — metrics already computed (%.1fs)", elapsed)
        return 0

    def _build_dataframe() -> Tuple[bytes, object]:
        t_df = time.monotonic()
        with open(path, "rb") as f:
            mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
            file_hash_local = hashlib.md5(mm).digest()
            reader = DataLogReader(mm)
            df_local = WPILogToDataFrame(reader)
        log.info("  DataFrame built: %d rows (%.1fs)", len(df_local), time.monotonic() - t_df)
        return file_hash_local, df_local

    # ── Phase 1 + 2: Overlap Influx streaming with DataFrame build when needed ──
    if not influx_done:
        log.info("  Running Influx upload and DataFrame build in parallel ...")
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            influx_future = pool.submit(
                stream_raw_data,
                path,
                filename,
                info["dt"],
                info.get("event") or "off-field",
                info.get("matchInfo") or "off-field",
            )
            df_future = pool.submit(_build_dataframe)

            n_pts = influx_future.result()
            file_hash, df = df_future.result()

        log.info("  InfluxDB stream: %d points", n_pts)
    else:
        file_hash, df = _build_dataframe()

    # Extract FMS match info from log data itself, but do not overwrite
    # valid filename-derived values with off-field fallbacks.
    fms_event, fms_match = extract_fms_info(df)
    if fms_event != "off-field":
        info["event"] = fms_event
    if fms_match != "off-field":
        info["matchInfo"] = fms_match

    info["event"] = info.get("event") or "off-field"
    info["matchInfo"] = info.get("matchInfo") or "off-field"

    # ── Phase 3: Evaluate metric groups in parallel ───────────────────────
    # Build the list of groups that actually need computing
    groups_to_run = []
    for group in groups:
        with Session(engine) as sess:
            prev = sess.scalar(
                Select(Metric.id)
                .where(Metric.file_hash == file_hash)
                .where(Metric.metric_hash == group.hash)
            )
        if prev is None:
            groups_to_run.append(group)

    if not groups_to_run:
        log.info("  All groups already computed for %s", filename)
        return 0

    def _run_group(group: GroupInfo) -> Tuple[str, GroupInfo]:
        """Evaluate all metrics in a single group. Thread-safe (read-only on df)."""
        t_group = time.monotonic()
        ginfo = evaluate_group(group, df)
        log.info("    Group %s: %d metrics, %d events (%.1fs)",
                 group.name, len(ginfo.metrics), len(ginfo.events), time.monotonic() - t_group)
        return group.name, ginfo

    t_metrics = time.monotonic()
    results: Dict[str, GroupInfo] = {}

    if len(groups_to_run) == 1:
        # No need for thread pool overhead with a single group
        gname, ginfo = _run_group(groups_to_run[0])
        results[gname] = ginfo
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_METRIC_WORKERS) as pool:
            futures = {pool.submit(_run_group, g): g for g in groups_to_run}
            for future in concurrent.futures.as_completed(futures):
                try:
                    gname, ginfo = future.result()
                    results[gname] = ginfo
                except Exception:
                    failed_group = futures[future]
                    log.error("Metric group %s failed", failed_group.name, exc_info=True)

    log.info("  Metrics: %d groups evaluated (%.1fs)", len(results), time.monotonic() - t_metrics)

    # Free DataFrame memory before DB writes
    del df

    if not results:
        return 0

    # Write JSON backup
    try:
        jDict: dict = {"hash": file_hash.hex()}
        for key in results:
            jDict[key] = {
                "hash": results[key].hash.hex(),
                "metrics": {m: list(r) for m, r in results[key].metrics.items()},
                "events": [e.as_dict() for e in results[key].events],
            }
        ts = str(datetime.datetime.today()).replace(" ", "_").replace(".", "-").replace(":", "-")
        jFilePath = os.path.join(METRICS_DIR, f"{filename.replace('.', '_')}_{ts}.json")
        with open(jFilePath, "w") as f:
            json.dump(jDict, f)
    except Exception as e:
        log.warning("JSON write failed: %s", e)

    # Write to database
    n_rows = 0
    n_events = 0
    with Session(engine) as sess:
        for gname, ginfo in results.items():
            rows = [
                Metric(
                    file_hash=file_hash,
                    metric_hash=ginfo.hash,
                    file_name=info["fileName"],
                    group=gname,
                    metric=mname,
                    value=r.text,
                    value_num=r.value,
                    unit=r.unit,
                    stoplight=r.severity,
                    log_timestamp=info["dt"],
                    event_key=info["event"],
                    match_info=info["matchInfo"],
                )
                for mname, r in ginfo.metrics.items()
            ]
            event_rows = [
                EventRow(
                    file_hash=file_hash,
                    file_name=info["fileName"],
                    group=gname,
                    type=e.type,
                    device=e.device,
                    device_name=device_name(e.device),
                    start_us=int(e.start_us),
                    end_us=int(e.end_us),
                    severity=int(e.severity),
                    detail=e.detail[:1000],
                    log_timestamp=info["dt"],
                    event_key=info["event"],
                    match_info=info["matchInfo"],
                )
                for e in ginfo.events
            ]
            # Replace, don't append: rows from an older version of the group
            # or thresholds for this file must not stay behind.
            replace_group_results(sess, info["fileName"], gname, rows, event_rows)
            n_rows += len(rows)
            n_events += len(event_rows)
        sess.commit()

    elapsed = time.monotonic() - t0
    log.info("  ✓ %d metrics and %d events written to DB (%.1fs)", n_rows, n_events, elapsed)
    return n_rows


# ── File System Watcher ───────────────────────────────────────────────────────
class HootDirectoryHandler(FileSystemEventHandler):
    """Watches input-logs/ and processes new hoot directories after they settle.

    "Settle" means no new filesystem events for SETTLE_SECONDS — this ensures
    all files in a directory have finished being copied before we start
    processing.
    """

    def __init__(self, groups: List[GroupInfo]):
        super().__init__()
        self.groups = groups
        self._timers: Dict[str, threading.Timer] = {}
        self._lock = threading.Lock()

    def _schedule_processing(self, dir_path: str):
        """(Re-)schedule processing of a directory after the settle period."""
        with self._lock:
            if dir_path in self._timers:
                self._timers[dir_path].cancel()
            timer = threading.Timer(SETTLE_SECONDS, self._process_directory, args=[dir_path])
            timer.daemon = True
            timer.start()
            self._timers[dir_path] = timer

    def _schedule_wpilog(self, file_path: str):
        """(Re-)schedule processing of a wpilog file after the settle period."""
        with self._lock:
            if file_path in self._timers:
                self._timers[file_path].cancel()
            timer = threading.Timer(SETTLE_SECONDS, self._process_wpilog, args=[file_path])
            timer.daemon = True
            timer.start()
            self._timers[file_path] = timer

    def _schedule_hoot(self, file_path: str):
        """(Re-)schedule processing of a hoot file dropped directly in INPUT_DIR.

        Uses INPUT_DIR as the key so that multiple hoots arriving together
        are batched into a single process_hoot_directory() call after they
        all settle.
        """
        key = INPUT_DIR + ":hoots"
        with self._lock:
            if key in self._timers:
                self._timers[key].cancel()
            timer = threading.Timer(SETTLE_SECONDS, self._process_loose_hoots)
            timer.daemon = True
            timer.start()
            self._timers[key] = timer

    def _process_loose_hoots(self):
        key = INPUT_DIR + ":hoots"
        with self._lock:
            self._timers.pop(key, None)

        try:
            total = process_hoot_directory(INPUT_DIR, self.groups)
            if total:
                log.info("Loose hoot files complete: %d metrics written", total)
        except Exception:
            log.error("Error processing loose hoot files in input-logs/", exc_info=True)

    def _process_wpilog(self, file_path: str):
        with self._lock:
            self._timers.pop(file_path, None)

        if not os.path.isfile(file_path):
            return

        fname = os.path.basename(file_path)
        dest = os.path.join(LOGS_DIR, fname)
        try:
            if not os.path.exists(dest):
                shutil.move(file_path, dest)
                log.info("Moved %s → archive/logs/", fname)
            else:
                os.remove(file_path)
            n = analyze_log(dest, self.groups)
            if n:
                log.info("  ✓ %s: %d metrics written", fname, n)
        except Exception:
            log.error("Error processing wpilog %s", fname, exc_info=True)

    def _process_directory(self, dir_path: str):
        with self._lock:
            self._timers.pop(dir_path, None)

        if not os.path.isdir(dir_path):
            return

        # Find all directories containing .hoot files (may be nested)
        hoot_dirs = []
        for dirpath, _, filenames in os.walk(dir_path):
            if any(f.endswith(".hoot") for f in filenames):
                hoot_dirs.append(dirpath)

        if not hoot_dirs:
            return

        try:
            total = 0
            for hd in sorted(hoot_dirs):
                total += process_hoot_directory(hd, self.groups)
            # Clean up empty parent directories
            for root, dirs, files in os.walk(dir_path, topdown=False):
                if root == dir_path:
                    continue
                try:
                    os.rmdir(root)
                except OSError:
                    pass
            try:
                os.rmdir(dir_path)
            except OSError:
                pass
            if total:
                log.info("Directory %s complete: %d metrics written", os.path.basename(dir_path), total)
        except Exception:
            log.error("Error processing %s", dir_path, exc_info=True)

    def on_any_event(self, event: FileSystemEvent):
        src = event.src_path
        rel = os.path.relpath(src, INPUT_DIR)

        # Handle wpilog/hoot files dropped directly in INPUT_DIR
        if os.sep not in rel and src.endswith(".wpilog"):
            self._schedule_wpilog(src)
            return
        if os.sep not in rel and src.endswith(".hoot"):
            self._schedule_hoot(src)
            return

        top_dir = rel.split(os.sep)[0]
        if top_dir == ".":
            return
        target = os.path.join(INPUT_DIR, top_dir)
        if os.path.isdir(target):
            self._schedule_processing(target)


# ── Initial Scan ──────────────────────────────────────────────────────────────
def initial_scan(groups: List[GroupInfo]):
    """Process any pending hoot directories and unanalyzed wpilog files."""
    stale = logfiles.cleanup_stale_conversions(LOGS_DIR)
    if stale:
        log.info("Initial scan: removed %d unfinished conversion(s) left by a previous run", stale)
    if os.path.isdir(INPUT_DIR):
        # Move wpilog files from input-logs/ to archive/logs/
        wpilog_moved = 0
        for fname in sorted(os.listdir(INPUT_DIR)):
            if not fname.endswith(".wpilog"):
                continue
            src = os.path.join(INPUT_DIR, fname)
            if not os.path.isfile(src):
                continue
            dest = os.path.join(LOGS_DIR, fname)
            if not os.path.exists(dest):
                shutil.move(src, dest)
                log.info("  Moved %s → archive/logs/", fname)
            else:
                os.remove(src)
            wpilog_moved += 1
        if wpilog_moved:
            log.info("Initial scan: moved %d wpilog files from input-logs/", wpilog_moved)

        # Find hoot directories recursively (may be nested)
        pending = []
        for dirpath, _, filenames in os.walk(INPUT_DIR):
            if any(f.endswith(".hoot") for f in filenames):
                pending.append(dirpath)
        pending.sort()

        # Move rio-only hoot files out of input-logs/ (archived, or deleted
        # when RIO_HOOT_ACTION=delete) and drop directories left empty.
        rio_handled = 0
        for hoot_dir in list(pending):
            hoot_files = sorted(glob.glob(os.path.join(hoot_dir, "*.hoot")))
            for rio_file in [h for h in hoot_files if is_rio_filename(h)]:
                handle_rio_hoot(rio_file)
                rio_handled += 1
            # If directory now has no .hoot files, remove it
            remaining_hoots = sorted(glob.glob(os.path.join(hoot_dir, "*.hoot")))
            if not remaining_hoots:
                pending.remove(hoot_dir)
                if os.path.normpath(hoot_dir) != os.path.normpath(INPUT_DIR):
                    try:
                        os.rmdir(hoot_dir)
                        log.info("  Removed empty rio hoot directory: %s", os.path.basename(hoot_dir))
                    except OSError as e:
                        log.warning("  Failed to remove hoot directory %s: %s", os.path.basename(hoot_dir), e)
        if rio_handled:
            log.info("Initial scan: %d rio hoot file(s) moved out of input-logs/", rio_handled)

        if pending:
            log.info("Initial scan: %d hoot directories to process", len(pending))
            for i, hoot_dir in enumerate(pending, 1):
                log.info("[QUEUE] [%d/%d] %s", i, len(pending), os.path.basename(hoot_dir))
                process_hoot_directory(hoot_dir, groups)
            # Clean up empty parent directories left after hoot processing
            for dirpath, dirnames, filenames in os.walk(INPUT_DIR, topdown=False):
                if dirpath == INPUT_DIR:
                    continue
                try:
                    os.rmdir(dirpath)
                except OSError:
                    pass

    # Analyze any unprocessed wpilog files
    logs = sorted(f for f in os.listdir(LOGS_DIR) if f.endswith(".wpilog"))
    if logs:
        log.info("Initial scan: checking %d wpilog files for unrun metrics", len(logs))
        total = 0

        def _analyze_one(args):
            idx, logfile = args
            log.info("  [%d/%d] %s", idx, len(logs), logfile)
            return analyze_log(os.path.join(LOGS_DIR, logfile), groups)

        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_FILE_WORKERS) as pool:
            results = pool.map(_analyze_one, enumerate(logs, 1))
            total = sum(results)

        if total:
            log.info("Initial scan complete: %d metrics written", total)
        else:
            log.info("Initial scan complete: all metrics up to date")


# ── Main ───────────────────────────────────────────────────────────────────────
def main():
    log.info("=" * 60)
    log.info("Robot Telemetry Service — Power Play (FRC 4607)")
    log.info("=" * 60)

    if not os.path.isfile(OWLET_BIN):
        log.error("owlet binary not found at %s", OWLET_BIN)
        sys.exit(1)

    problems = schema_problems(engine)
    if problems:
        log.error("Database schema is older than this code: %s", "; ".join(problems))
        log.error("Run `alembic upgrade head` in %s, then start the service again.", BASE_DIR)
        sys.exit(1)

    # Load metric groups
    groups = load_groups()
    log.info("Loaded %d groups: %s", len(groups), ", ".join(g.name for g in groups))

    # Start watching for new files BEFORE the initial scan so nothing
    # is missed if files arrive while the scan is running.
    handler = HootDirectoryHandler(groups)
    observer = Observer()
    observer.schedule(handler, INPUT_DIR, recursive=True)
    observer.start()
    log.info("Watching %s for new hoot files ...  (send SIGTERM or Ctrl+C to stop)", INPUT_DIR)

    # Process anything already pending
    initial_scan(groups)
    log.info("Ready — watching for new files")

    # Graceful shutdown
    shutdown = threading.Event()

    def on_signal(signum, _frame):
        log.info("Received signal %d, shutting down ...", signum)
        shutdown.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    try:
        shutdown.wait()
    finally:
        observer.stop()
        observer.join()
        log.info("Service stopped.")


if __name__ == "__main__":
    main()
