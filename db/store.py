"""Writes of analysis results, kept apart from run.py so they can be tested."""

from __future__ import annotations

from typing import Iterable, List

import sqlalchemy
from sqlalchemy.orm import Session

from db.metric import Event, Metric

REQUIRED_COLUMNS = {
    "metrics": {"value_num", "unit"},
    "events": {"type", "device", "start_us", "end_us", "severity", "detail"},
}


def schema_problems(engine) -> List[str]:
    """Columns or tables the running code needs and the database lacks.

    Base.metadata.create_all() creates missing tables but never adds a column
    to an existing one, so an older `metrics` table needs
    `alembic upgrade head`.
    """
    inspector = sqlalchemy.inspect(engine)
    problems: List[str] = []
    for table, required in REQUIRED_COLUMNS.items():
        if not inspector.has_table(table):
            problems.append(f"table {table} is missing")
            continue
        have = {c["name"] for c in inspector.get_columns(table)}
        for column in sorted(required - have):
            problems.append(f"column {table}.{column} is missing")
    return problems


def replace_group_results(
    sess: Session,
    file_name: str,
    group: str,
    metrics: Iterable[Metric],
    events: Iterable[Event] = (),
) -> None:
    """Replace everything stored for one (log file, group) with new rows.

    Earlier rows for the same file and group are deleted first, whatever
    group-file hash they were computed with.  Without this, a group or
    threshold change left the old rows in place: totals doubled and a fixed
    false red stayed red, because the dashboards select by file name.
    The caller commits.
    """
    sess.execute(
        sqlalchemy.delete(Metric).where(Metric.file_name == file_name, Metric.group == group)
    )
    sess.execute(
        sqlalchemy.delete(Event).where(Event.file_name == file_name, Event.group == group)
    )
    sess.add_all(list(metrics))
    sess.add_all(list(events))
