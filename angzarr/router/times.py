"""An author's times, which are ``datetime`` with a zone, on their way to the
wire."""

from __future__ import annotations

from datetime import datetime

from google.protobuf.timestamp_pb2 import Timestamp

from .. import _times
from .errors import TIME_WITHOUT_ZONE, CodedError


def to_timestamp(moment: datetime) -> Timestamp:
    """``moment`` on the wire; ``TIME_WITHOUT_ZONE``, a defect of the author's,
    for one that does not say which instant it is."""
    if not _times.zoned(moment):
        raise CodedError(TIME_WITHOUT_ZONE, extras={_times.TIME: moment.isoformat()})
    return _times.timestamp(moment)
