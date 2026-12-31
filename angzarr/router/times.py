"""An author's times, a ``datetime`` with its zone and a ``timedelta``, to and
from the wire. What the wire has finer than a microsecond is cut off."""

from __future__ import annotations

from datetime import datetime, timedelta

from google.protobuf.duration_pb2 import Duration
from google.protobuf.timestamp_pb2 import Timestamp

from .. import _times
from .errors import TIME_WITHOUT_ZONE, CodedError


def to_timestamp(moment: datetime) -> Timestamp:
    """``moment`` on the wire; ``TIME_WITHOUT_ZONE``, a defect of the author's,
    for one that does not say which instant it is."""
    if not _times.zoned(moment):
        raise CodedError(TIME_WITHOUT_ZONE, extras={_times.TIME: moment.isoformat()})
    return _times.timestamp(moment)


def from_timestamp(held: Timestamp) -> datetime:
    """The time ``held`` is, in UTC."""
    return _times.moment(held)


def to_duration(span: timedelta) -> Duration:
    """``span`` on the wire."""
    return _times.duration(span)


def from_duration(held: Duration) -> timedelta:
    """The span ``held`` is."""
    return _times.span(held)
