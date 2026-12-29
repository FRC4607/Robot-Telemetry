import sqlalchemy
from sqlalchemy.orm import DeclarativeBase, mapped_column, Mapped
from db.engine import engine
from typing import Optional
import datetime


class Base(DeclarativeBase):
    """The base for all of the tables in the database."""

    pass


class Metric(Base):
    """The results of one specific metric ran against a specific log file.

    stoplight: 2 critical, 1 warning, 0 ok, -1 not evaluated (signal not in
    the log), -2 the metric raised an error.
    value is the operator-facing text.  value_num / unit hold the same result
    as a number when there is one, so results can be compared across logs.
    """

    __tablename__ = "metrics"
    __table_args__ = (
        sqlalchemy.Index("ix_metrics_file_group_metric", "file_name", "group", "metric"),
    )
    id: Mapped[int] = mapped_column(
        sqlalchemy.Integer, primary_key=True, autoincrement=True, nullable=False
    )
    file_hash: Mapped[bytes] = mapped_column(sqlalchemy.LargeBinary(16), nullable=False)
    metric_hash: Mapped[bytes] = mapped_column(sqlalchemy.LargeBinary(16), nullable=False)
    file_name: Mapped[str] = mapped_column(sqlalchemy.Unicode(1024), nullable=False)
    group: Mapped[str] = mapped_column(sqlalchemy.Unicode(1024), nullable=False)
    metric: Mapped[str] = mapped_column(sqlalchemy.Unicode(1024), nullable=False)
    value: Mapped[str] = mapped_column(sqlalchemy.Unicode(1024), nullable=False)
    stoplight: Mapped[int] = mapped_column(sqlalchemy.SmallInteger, nullable=False)
    metric_timestamp: Mapped[datetime.datetime] = mapped_column(
        sqlalchemy.DateTime, nullable=False, server_default=sqlalchemy.func.now()
    )
    log_timestamp: Mapped[Optional[datetime.datetime]] = mapped_column(
        sqlalchemy.DateTime, nullable=True
    )
    event_key: Mapped[Optional[str]] = mapped_column(sqlalchemy.Unicode(256), nullable=True)
    match_info: Mapped[Optional[str]] = mapped_column(sqlalchemy.Unicode(16), nullable=True)
    value_num: Mapped[Optional[float]] = mapped_column(sqlalchemy.Float(53), nullable=True)
    unit: Mapped[Optional[str]] = mapped_column(sqlalchemy.Unicode(32), nullable=True)


class Event(Base):
    """One detected occurrence in a log: a fault flag, frame gap, voltage dip ...

    start_us / end_us are log timestamps in microseconds, the same timebase
    as the wpilog records.  `type` is the detector's event type and `device`
    the Phoenix device tag ("TalonFX-23"), "bus", "robot" or "swerve".
    """

    __tablename__ = "events"
    __table_args__ = (
        sqlalchemy.Index("ix_events_file_group", "file_name", "group"),
    )
    id: Mapped[int] = mapped_column(
        sqlalchemy.Integer, primary_key=True, autoincrement=True, nullable=False
    )
    file_hash: Mapped[bytes] = mapped_column(sqlalchemy.LargeBinary(16), nullable=False)
    file_name: Mapped[str] = mapped_column(sqlalchemy.Unicode(1024), nullable=False)
    group: Mapped[str] = mapped_column(sqlalchemy.Unicode(1024), nullable=False)
    type: Mapped[str] = mapped_column(sqlalchemy.Unicode(128), nullable=False)
    device: Mapped[str] = mapped_column(sqlalchemy.Unicode(128), nullable=False)
    device_name: Mapped[Optional[str]] = mapped_column(sqlalchemy.Unicode(128), nullable=True)
    start_us: Mapped[int] = mapped_column(sqlalchemy.BigInteger, nullable=False)
    end_us: Mapped[int] = mapped_column(sqlalchemy.BigInteger, nullable=False)
    severity: Mapped[int] = mapped_column(sqlalchemy.SmallInteger, nullable=False)
    detail: Mapped[str] = mapped_column(sqlalchemy.Unicode(1024), nullable=False)
    created_timestamp: Mapped[datetime.datetime] = mapped_column(
        sqlalchemy.DateTime, nullable=False, server_default=sqlalchemy.func.now()
    )
    log_timestamp: Mapped[Optional[datetime.datetime]] = mapped_column(
        sqlalchemy.DateTime, nullable=True
    )
    event_key: Mapped[Optional[str]] = mapped_column(sqlalchemy.Unicode(256), nullable=True)
    match_info: Mapped[Optional[str]] = mapped_column(sqlalchemy.Unicode(16), nullable=True)


Base.metadata.create_all(engine)
