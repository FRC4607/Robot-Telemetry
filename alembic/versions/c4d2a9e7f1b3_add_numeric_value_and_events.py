"""add numeric metric value, unit, and the events table

Revision ID: c4d2a9e7f1b3
Revises: f59f1ff85c3e
Create Date: 2026-12-29 04:00:00.000000

Additive only: no existing row is changed or removed.  Each step checks the
live schema first, because db/metric.py calls create_all() at import and may
already have created the events table on a database that has not run this
migration yet.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "c4d2a9e7f1b3"
down_revision = "f59f1ff85c3e"
branch_labels = None
depends_on = None


def _columns(inspector, table):
    return {c["name"] for c in inspector.get_columns(table)}


def _indexes(inspector, table):
    return {i["name"] for i in inspector.get_indexes(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())

    have = _columns(inspector, "metrics")
    if "value_num" not in have:
        op.add_column("metrics", sa.Column("value_num", sa.Float(53), nullable=True))
    if "unit" not in have:
        op.add_column("metrics", sa.Column("unit", sa.Unicode(32), nullable=True))
    if "ix_metrics_file_group_metric" not in _indexes(inspector, "metrics"):
        op.create_index("ix_metrics_file_group_metric", "metrics", ["file_name", "group", "metric"])

    if not inspector.has_table("events"):
        op.create_table(
            "events",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True, nullable=False),
            sa.Column("file_hash", sa.LargeBinary(16), nullable=False),
            sa.Column("file_name", sa.Unicode(1024), nullable=False),
            sa.Column("group", sa.Unicode(1024), nullable=False),
            sa.Column("type", sa.Unicode(128), nullable=False),
            sa.Column("device", sa.Unicode(128), nullable=False),
            sa.Column("device_name", sa.Unicode(128), nullable=True),
            sa.Column("start_us", sa.BigInteger, nullable=False),
            sa.Column("end_us", sa.BigInteger, nullable=False),
            sa.Column("severity", sa.SmallInteger, nullable=False),
            sa.Column("detail", sa.Unicode(1024), nullable=False),
            sa.Column("created_timestamp", sa.DateTime, nullable=False, server_default=sa.func.now()),
            sa.Column("log_timestamp", sa.DateTime, nullable=True),
            sa.Column("event_key", sa.Unicode(256), nullable=True),
            sa.Column("match_info", sa.Unicode(16), nullable=True),
        )
        op.create_index("ix_events_file_group", "events", ["file_name", "group"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("events"):
        op.drop_table("events")
    if "ix_metrics_file_group_metric" in _indexes(inspector, "metrics"):
        op.drop_index("ix_metrics_file_group_metric", table_name="metrics")
    have = _columns(inspector, "metrics")
    if "unit" in have:
        op.drop_column("metrics", "unit")
    if "value_num" in have:
        op.drop_column("metrics", "value_num")
