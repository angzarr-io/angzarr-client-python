"""Times as Python has them, a ``datetime`` in UTC and a ``timedelta``, and as
protobuf does: a leaf that the router and the clients both use. Protobuf's times
have nanoseconds, Python's microseconds: what is finer is cut off."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from google.protobuf.duration_pb2 import Duration
from google.protobuf.timestamp_pb2 import Timestamp

#: The time of what carries none: the start of Unix time.
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

#: The arg of a refused time: the time.
TIME = "time"


def zoned(moment: datetime) -> bool:
    """Whether ``moment`` says which instant it is."""
    return moment.utcoffset() is not None


def timestamp(moment: datetime) -> Timestamp:
    """``moment``, one that is :func:`zoned`, on the wire."""
    held = Timestamp()
    held.FromDatetime(moment)
    return held


def moment(held: Timestamp | None) -> datetime:
    """The time ``held`` is, in UTC; :data:`EPOCH` for none."""
    return EPOCH if held is None else held.ToDatetime(tzinfo=UTC)


def duration(span: timedelta) -> Duration:
    """``span`` on the wire."""
    held = Duration()
    held.FromTimedelta(span)
    return held


def span(held: Duration) -> timedelta:
    """The span ``held`` is."""
    return held.ToTimedelta()
