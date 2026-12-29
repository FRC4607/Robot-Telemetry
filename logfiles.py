"""Log file handling that does not need the database or the watcher.

Split out of run.py so it can be unit tested: file-name parsing, hoot ->
wpilog conversion, and where rio-bus and unconvertible hoot files go.
"""

from __future__ import annotations

import datetime
import glob
import logging
import os
import re
import shutil
import subprocess
import tempfile
from typing import List, Optional

log = logging.getLogger("telemetry")

FAILED_CONVERSION_SUFFIX = "_failed-conversion"
_CONVERT_TMP_PREFIX = ".convert-"


def is_rio_filename(path_or_name: str) -> bool:
    """Return True for rio-only logs by known naming patterns."""
    name = os.path.basename(path_or_name).lower()
    return "_rio_" in name or name.startswith("rio_")


def get_info_from_log_name(name: str) -> dict:
    """Extract timestamp and event info from the log filename."""
    # Normalize segmented siblings (.2.wpilog, .3.wpilog) to the base filename
    # so the timestamp/event regex can match correctly.
    name_normalized = re.sub(r"\.\d+\.wpilog$", ".wpilog", name)
    base = name_normalized.rsplit(".", 1)[0]

    parts = base.split("_")

    # Format: EVENT_MATCH_<source>_YYYY-MM-DD_HH-MM-SS
    # Example: MNMI2_Q62_rio_2026-04-11_14-29-13.wpilog
    if (
        len(parts) >= 4
        and re.fullmatch(r"\d{4}-\d{2}-\d{2}", parts[-2])
        and re.fullmatch(r"\d{2}-\d{2}-\d{2}", parts[-1])
    ):
        try:
            dt = (
                datetime.datetime.strptime(
                    f"{parts[-2]}_{parts[-1]}", "%Y-%m-%d_%H-%M-%S"
                )
                .replace(tzinfo=datetime.timezone.utc)
                .astimezone()
            )
            event = parts[0] if parts[0] != "TBD" else None
            match = parts[1] if parts[1] != "TBD" else None
            return {"fileName": name, "dt": dt, "event": event, "matchInfo": match}
        except ValueError:
            pass

    date_match = re.search(r"(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})", base)
    if date_match:
        try:
            dt = (
                datetime.datetime.strptime(date_match.group(1), "%Y-%m-%d_%H-%M-%S")
                .replace(tzinfo=datetime.timezone.utc)
                .astimezone()
            )
            return {"fileName": name, "dt": dt, "event": None, "matchInfo": None}
        except ValueError:
            pass

    if len(parts) >= 3 and parts[1] != "TBD":
        try:
            dt = (
                datetime.datetime.strptime(f"{parts[1]}_{parts[2]}", "%Y%m%d_%H%M%S")
                .replace(tzinfo=datetime.timezone.utc)
                .astimezone()
            )
            event = parts[3] if len(parts) > 3 else None
            match = parts[4] if len(parts) > 4 else None
            return {"fileName": name, "dt": dt, "event": event, "matchInfo": match}
        except (ValueError, IndexError):
            pass

    return {"fileName": name, "dt": None, "event": None, "matchInfo": None}


# ── Hoot conversion ───────────────────────────────────────────────────────────
def wpilog_outputs(logs_dir: str, base: str) -> List[str]:
    """base.wpilog plus any base.N.wpilog segment files, primary file first."""
    primary = os.path.join(logs_dir, f"{base}.wpilog")
    out = [primary] if os.path.exists(primary) else []
    siblings = [
        p for p in glob.glob(os.path.join(glob.escape(logs_dir), f"{glob.escape(base)}.*.wpilog"))
        if re.fullmatch(re.escape(base) + r"\.\d+\.wpilog", os.path.basename(p))
    ]
    return out + sorted(siblings)


def convert_hoot(owlet_bin: str, hoot_path: str, logs_dir: str, timeout_s: Optional[float] = None) -> List[str]:
    """Convert one .hoot to .wpilog.  Returns every output path, or [] on failure.

    owlet writes into a private temporary directory under logs_dir and the
    results are moved into place with os.replace only after owlet exits 0.  A
    conversion that is killed half way therefore never leaves a truncated
    file under its final name.  Any extra files owlet produced next to the
    requested output (segment files) are moved and returned too, so the
    caller analyses the whole session.
    """
    base = os.path.splitext(os.path.basename(hoot_path))[0]
    primary = os.path.join(logs_dir, f"{base}.wpilog")
    if os.path.exists(primary):
        return wpilog_outputs(logs_dir, base)

    tmp_dir = tempfile.mkdtemp(prefix=f"{_CONVERT_TMP_PREFIX}{base}-", dir=logs_dir)
    try:
        tmp_out = os.path.join(tmp_dir, f"{base}.wpilog")
        try:
            result = subprocess.run(
                [owlet_bin, hoot_path, tmp_out, "-f", "wpilog"],
                capture_output=True, text=True, timeout=timeout_s,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.error("Conversion failed for %s: %s", os.path.basename(hoot_path), exc)
            return []
        if result.returncode != 0:
            log.error("Conversion failed for %s: %s", os.path.basename(hoot_path), result.stderr.strip())
            return []
        produced = sorted(f for f in os.listdir(tmp_dir) if f.endswith(".wpilog"))
        if not produced:
            log.error("Conversion of %s produced no wpilog file", os.path.basename(hoot_path))
            return []
        # Move segment files first and the primary file last: once the primary
        # name exists, the set is complete.
        primary_name = f"{base}.wpilog"
        for name in [f for f in produced if f != primary_name] + [f for f in produced if f == primary_name]:
            os.replace(os.path.join(tmp_dir, name), os.path.join(logs_dir, name))
        outputs = wpilog_outputs(logs_dir, base)
        return outputs or [os.path.join(logs_dir, f) for f in produced]
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def cleanup_stale_conversions(logs_dir: str) -> int:
    """Remove temporary conversion directories left by a killed process."""
    removed = 0
    for name in os.listdir(logs_dir):
        path = os.path.join(logs_dir, name)
        if name.startswith(_CONVERT_TMP_PREFIX) and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
    return removed


# ── Where unprocessed hoot files go ───────────────────────────────────────────
def _move_unique(src: str, dest_dir: str, dest_name: str) -> str:
    os.makedirs(dest_dir, exist_ok=True)
    stem, ext = os.path.splitext(dest_name)
    dest = os.path.join(dest_dir, dest_name)
    n = 1
    while os.path.exists(dest):
        dest = os.path.join(dest_dir, f"{stem}.{n}{ext}")
        n += 1
    shutil.move(src, dest)
    return dest


def archive_rio_hoot(hoot_path: str, hoot_archive: str) -> str:
    """Move a rio-bus hoot to <hoot_archive>/rio/.  It is not converted or analysed."""
    return _move_unique(hoot_path, os.path.join(hoot_archive, "rio"), os.path.basename(hoot_path))


def quarantine_failed_hoot(hoot_path: str, hoot_archive: str) -> str:
    """Move a hoot that owlet could not convert out of input-logs/.

    Same convention as upload rejections: kept in the hoot archive with a
    suffix before .hoot, so it is not retried on every restart and does not
    block its siblings.  To retry, move it back into input-logs/ without the
    suffix.
    """
    stem, ext = os.path.splitext(os.path.basename(hoot_path))
    return _move_unique(hoot_path, hoot_archive, f"{stem}{FAILED_CONVERSION_SUFFIX}{ext}")
