#!/usr/bin/env python3
"""
Trend report: compare the newest log session with the history, per metric.

Reads the numeric results (metrics.value_num) that run.py stores, builds one
series per (group, metric) ordered by log time, and judges the newest session
with analysis/trend.py: robust z against the rolling baseline, plus a drift
test.  Read-only: it writes nothing to the database.

Usage:
    python trend_report.py                      # all metrics, newest session vs history
    python trend_report.py --group wear power   # only these groups
    python trend_report.py --event MNMI2        # only sessions from one event
    python trend_report.py --all                # include metrics that are ok / learning
    python trend_report.py --json               # machine-readable

The database URL is RUN_DB_URL, or the local PostgreSQL default built from
DB_PASSWORD in .env (the same default run.py uses).

Session = one log file; .N.wpilog segment files are folded into their base
file (their values are averaged).  Off-field logs are included unless
--on-field-only is given.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from typing import Dict, List, Tuple
from urllib.parse import quote_plus

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from analysis import trend  # noqa: E402

_SEGMENT_RE = re.compile(r"\.\d+\.wpilog$")
_STATE_ORDER = {"critical": 0, "warning": 1, "learning": 2, "ok": 3}


def session_name(file_name: str) -> str:
    return _SEGMENT_RE.sub(".wpilog", file_name)


def build_series(rows) -> Dict[Tuple[str, str], List[Tuple[str, float, str]]]:
    """rows: (group, metric, file_name, sort_key, value_num, unit) -> per-metric session series.

    Returns {(group, metric): [(session, value, unit), ...]} oldest first.
    """
    grouped: Dict[Tuple[str, str], Dict[str, dict]] = defaultdict(dict)
    for group, metric, file_name, sort_key, value, unit in rows:
        if value is None:
            continue
        session = session_name(file_name)
        slot = grouped[(group, metric)].setdefault(session, {"sort": sort_key, "values": [], "unit": unit})
        slot["values"].append(float(value))
        if sort_key is not None and (slot["sort"] is None or sort_key < slot["sort"]):
            slot["sort"] = sort_key
    series = {}
    for key, sessions in grouped.items():
        ordered = sorted(sessions.items(), key=lambda kv: (kv[1]["sort"] is None, str(kv[1]["sort"]), kv[0]))
        series[key] = [(name, sum(s["values"]) / len(s["values"]), s["unit"]) for name, s in ordered]
    return series


def evaluate_all(series, **kwargs) -> List[dict]:
    out = []
    for (group, metric), points in series.items():
        result = trend.evaluate([v for _, v, _ in points], **kwargs)
        out.append({
            "group": group, "metric": metric, "unit": points[-1][2],
            "session": points[-1][0], "state": result.state, "reason": result.reason,
            "sessions": result.n, "latest": result.latest, "baseline": result.baseline,
            "z": result.z, "slope": result.slope, "p_value": result.p_value,
        })
    out.sort(key=lambda r: (_STATE_ORDER[r["state"]], -abs(r["z"] or 0.0), r["group"], r["metric"]))
    return out


def fetch_rows(engine, groups=None, event=None, on_field_only=False):
    import sqlalchemy

    where = ["value_num IS NOT NULL"]
    params = {}
    if groups:
        where.append('"group" IN :groups')
        params["groups"] = tuple(groups)
    if event:
        where.append("event_key = :event")
        params["event"] = event
    if on_field_only:
        where.append("LOWER(COALESCE(event_key, 'off-field')) <> 'off-field'")
    sql = sqlalchemy.text(
        'SELECT "group", metric, file_name, COALESCE(log_timestamp, metric_timestamp), value_num, unit '
        "FROM metrics WHERE " + " AND ".join(where)
    )
    if groups:
        sql = sql.bindparams(sqlalchemy.bindparam("groups", expanding=True))
    with engine.connect() as conn:
        return conn.execute(sql, params).all()


def _default_db_url() -> str:
    url = os.environ.get("RUN_DB_URL")
    if url:
        return url
    from keys import DB_PASSWORD

    return f"postgresql+psycopg2://postgres:{quote_plus(DB_PASSWORD)}@127.0.0.1:5432/stoplight"


def _fmt(value, digits=3):
    return "-" if value is None else f"{value:.{digits}g}"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Compare the newest log session with history, per metric")
    parser.add_argument("--group", nargs="*", help="only these metric groups")
    parser.add_argument("--event", help="only sessions with this event key")
    parser.add_argument("--on-field-only", action="store_true", help="leave out off-field logs")
    parser.add_argument("--all", action="store_true", help="also list metrics that are ok or still learning")
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--min-sessions", type=int, default=6)
    parser.add_argument("--baseline-window", type=int, default=15)
    args = parser.parse_args(argv)

    import sqlalchemy

    engine = sqlalchemy.create_engine(_default_db_url())
    rows = fetch_rows(engine, args.group, args.event, args.on_field_only)
    results = evaluate_all(build_series(rows), min_sessions=args.min_sessions, baseline_window=args.baseline_window)
    shown = results if args.all else [r for r in results if r["state"] in ("critical", "warning")]

    if args.json:
        print(json.dumps(shown, indent=2, default=str))
        return 0

    counts = defaultdict(int)
    for r in results:
        counts[r["state"]] += 1
    print(f"{len(results)} metrics with numeric history: "
          + ", ".join(f"{counts[s]} {s}" for s in ("critical", "warning", "ok", "learning")))
    if not shown:
        print("Nothing to report." if results else "No numeric metric rows found.")
        return 0
    print(f"{'state':9} {'group':14} {'metric':40} {'latest':>10} {'baseline':>10} {'z':>7} {'n':>3}  reason")
    for r in shown:
        unit = f" {r['unit']}" if r["unit"] else ""
        print(f"{r['state']:9} {r['group']:14} {r['metric'][:40]:40} {_fmt(r['latest']) + unit:>10} "
              f"{_fmt(r['baseline']):>10} {_fmt(r['z'], 2):>7} {r['sessions']:>3}  {r['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
