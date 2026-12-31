"""Times as Python has them, a ``datetime`` in UTC and a ``timedelta``, and as
protobuf does: a leaf that the router and the clients both use. Protobuf's times
have nanoseconds, Python's microseconds: what is finer is cut off."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from google.protobuf.duration_pb2 import Duration
from google.protobuf.timestamp_pb2 import Timestamp

#: The time of what carries none: the start of Unix time.
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

#: The keys of a time that is refused: one that does not say its zone, and one
#: that the other side cannot hold; and their arg, the time.
TIME_WITHOUT_ZONE = "TIME_WITHOUT_ZONE"
TIME_OUT_OF_RANGE = "TIME_OUT_OF_RANGE"
TIME = "time"


class BadTime(ValueError):
    """A time that is refused: the ``code`` why, and the ``details``. Each layer
    raises it as an error of its own."""

    def __init__(self, code: str, time: str) -> None:
        super().__init__(code, time)
        self.code = code
        self.details = {TIME: time}


def _held(convert: Callable, value, shown: str):
    """``convert(value)``; ``TIME_OUT_OF_RANGE``, shown as ``shown``, when the
    other side cannot hold it."""
    try:
        return convert(value)
    except (ValueError, OverflowError):
        raise BadTime(TIME_OUT_OF_RANGE, shown) from None


def _shown(held: Timestamp | Duration) -> str:
    return f"{held.seconds}s {held.nanos}ns"


def timestamp(moment: datetime) -> Timestamp:
    """``moment`` on the wire; refused when it does not say which instant it is."""
    if moment.utcoffset() is None:
        raise BadTime(TIME_WITHOUT_ZONE, moment.isoformat())
    held = Timestamp()
    _held(held.FromDatetime, moment, moment.isoformat())
    return held


def moment(held: Timestamp) -> datetime:
    """The time ``held`` is, in UTC."""
    return _held(held.ToDatetime, UTC, _shown(held))


def duration(span: timedelta) -> Duration:
    """``span`` on the wire."""
    held = Duration()
    _held(held.FromTimedelta, span, str(span))
    # A span beyond what the wire takes is written all the same, and found there.
    _held(lambda written: written.ToJsonString(), held, str(span))
    return held


def span(held: Duration) -> timedelta:
    """The span ``held`` is."""
    return _held(lambda held: held.ToTimedelta(), held, _shown(held))
