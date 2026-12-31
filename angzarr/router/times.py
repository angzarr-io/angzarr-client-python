"""An author's times, a ``datetime`` with its zone and a ``timedelta``, to and
from the wire. What the wire has finer than a microsecond is cut off. One that
is refused is a defect that no repeat mends: ``TIME_WITHOUT_ZONE`` for a time
that does not say which instant it is, ``TIME_OUT_OF_RANGE`` for one that the
other side cannot hold, outside the years 1 to 9999 say."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

from google.protobuf.duration_pb2 import Duration
from google.protobuf.timestamp_pb2 import Timestamp

from .. import _times
from .errors import CodedError


def _coded(convert: Callable, value):
    try:
        return convert(value)
    except _times.BadTime as bad:
        raise CodedError(bad.code, extras=bad.details) from None


def to_timestamp(moment: datetime) -> Timestamp:
    """``moment`` on the wire."""
    return _coded(_times.timestamp, moment)


def from_timestamp(held: Timestamp) -> datetime:
    """The time ``held`` is, in UTC."""
    return _coded(_times.moment, held)


def recorded(held: Timestamp | None) -> datetime:
    """When what carries ``held`` was recorded: the start of Unix time for what
    carries none."""
    return _times.EPOCH if held is None else from_timestamp(held)


def to_duration(span: timedelta) -> Duration:
    """``span`` on the wire."""
    return _coded(_times.duration, span)


def from_duration(held: Duration) -> timedelta:
    """The span ``held`` is."""
    return _coded(_times.span, held)
