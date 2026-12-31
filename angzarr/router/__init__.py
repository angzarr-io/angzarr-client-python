"""The angzarr router, native Python (decision 14.42): what runs between a
delivery the coordinator built and business code, and between business
code and the answer, on the component contract's messages
(``io.angzarr.component.v1``, decision 14.118). It routes by type URL,
folds the starting state and the pages it is given, runs a command's or a
fact's handler and its continuations (Handle, Record), a policy's reaction to
an event and its one refusal callback (React, HandleRefusal), a projector
(Project), a reactor (Verdict, React, HandleRefusal) and an upcaster sidecar's rules (:class:`UpcasterDispatch`, Upcast), and turns
whatever escapes business code into a key and its args. Everything else
(upcasting on the read and input paths, admission, snapshots, envelope
checks, descriptor validation, output checks and stamping, conflict
judgement) is the coordinator's. The handler-contract tier of
angzarr-project is its complete contract."""

from .aggregate import (
    AggregateDispatch,
    Emit,
    NotIdempotent,
    Rebuilder,
    end_stream,
)
from .alarm import Alarm, CancelledAlarm, alarm, cancel_alarm
from .calls import Delivery, EventCall, HandleCall, History, RecordCall
from .context import (
    CommandContext,
    PageContext,
    current_cover,
    current_page,
)
from .errors import (
    Bug,
    CodedError,
    GrpcCode,
    Refused,
    RetryableBug,
    RetryableStatus,
    UnclassifiedError,
    any_decode_error,
    pack,
)
from .event_context import PolicyContext, ProjectionContext, StreamRoot
from .policy import PolicyDispatch, RefusalContext, command, fact
from .projector import ProjectorDispatch
from .reactor import Deliver, ReactorContext, ReactorDispatch, Skip
from .router import Router
from .times import from_duration, from_timestamp, to_duration, to_timestamp
from .upcaster import UpcasterDispatch

__all__ = [
    "AggregateDispatch",
    "Alarm",
    "Bug",
    "CancelledAlarm",
    "CodedError",
    "CommandContext",
    "Deliver",
    "Delivery",
    "Emit",
    "EventCall",
    "GrpcCode",
    "HandleCall",
    "History",
    "NotIdempotent",
    "PageContext",
    "PolicyContext",
    "PolicyDispatch",
    "ProjectionContext",
    "ProjectorDispatch",
    "ReactorContext",
    "ReactorDispatch",
    "Rebuilder",
    "RecordCall",
    "RefusalContext",
    "Refused",
    "RetryableBug",
    "RetryableStatus",
    "Router",
    "Skip",
    "StreamRoot",
    "UnclassifiedError",
    "UpcasterDispatch",
    "alarm",
    "any_decode_error",
    "cancel_alarm",
    "command",
    "current_cover",
    "current_page",
    "end_stream",
    "fact",
    "from_duration",
    "from_timestamp",
    "pack",
    "to_duration",
    "to_timestamp",
]
