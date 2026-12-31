"""How a policy sets and cancels an alarm (angzarr-project
docs/design/scheduler.md). An alarm belongs to a stream, its target, which is
told by the fact RecordAlarm once the time is reached. It is a command for the
scheduler's own stream for that target, whose root is computed from it: the same
in every language, so that a cancel finds its alarm."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .._ids import natural_root
from ..proto.io.angzarr.component.v1 import policy_pb2 as cpb
from ..proto.io.angzarr.scheduler.v1 import scheduler_pb2
from .errors import pack
from .event_context import StreamRoot
from .times import to_timestamp

_SCHEDULER = "scheduler"


def _output(target: StreamRoot, message) -> cpb.Output:
    """``message`` for the scheduler's stream for ``target``."""
    named = f"{target.aggregate}/{target.uuid}"
    root = natural_root(_SCHEDULER, named)
    return cpb.Output(cover=StreamRoot(_SCHEDULER, root).cover(), command=pack(message))


@dataclass(frozen=True)
class Alarm:
    """An alarm to set, or to move when it is set already (:func:`alarm`)."""

    target: StreamRoot
    name: str
    at: datetime

    def __post_init__(self) -> None:
        to_timestamp(self.at)

    def output(self) -> cpb.Output:
        """The command that sets it."""
        arm = scheduler_pb2.ArmAlarm(
            target=self.target.cover(), alarm_id=self.name, at=to_timestamp(self.at)
        )
        return _output(self.target, arm)


@dataclass(frozen=True)
class CancelledAlarm:
    """An alarm to cancel (:func:`cancel_alarm`)."""

    target: StreamRoot
    name: str

    def output(self) -> cpb.Output:
        """The command that cancels it."""
        cancel = scheduler_pb2.CancelAlarm(
            target=self.target.cover(), alarm_id=self.name
        )
        return _output(self.target, cancel)


def alarm(target: StreamRoot, name: str, at: datetime) -> Alarm:
    """The alarm ``name`` of ``target``, which is sent RecordAlarm once ``at`` is
    reached. Set already, it moves to ``at``. A time without a zone is refused
    (``TIME_WITHOUT_ZONE``)."""
    return Alarm(target, name, at)


def cancel_alarm(target: StreamRoot, name: str) -> CancelledAlarm:
    """The cancel of the alarm ``name`` of ``target``. One that is not set is left
    as it is."""
    return CancelledAlarm(target, name)
