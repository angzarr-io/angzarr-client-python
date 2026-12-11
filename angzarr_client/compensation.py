"""A process manager's compensation (angzarr decision 14.74): each step it
completes paired, in code, with the undo that reverses it, and the rollback
built from them, so an author never writes it twice. angzarr-embedded's
markup (``markup::Compensation``) is its Rust twin; the handler-contract
tier's ``compensation.feature`` keeps the two equal.

A process manager handles events only (decision 14.118): a step completes
when its destination records the event that says so, which the PM records
as an event of its own. The journal is the PM's own events, folded into its
state: a step is completed once its recording event is folded, and the
state says so (a step's ``recorded``). A rollback starts from either of the
PM's calls, React handed an event meaning the work cannot finish or
ReactToRefusal handed the refusal of a command it sent (the owner's ruling
Q6), and both answer the same :class:`~angzarr_client.router.Reaction`: the
failed event, and each completed step's undo, newest first, which the PM
sends itself in the same outbox write. An undo is a fact of the step's
destination (decision 14.83), so it is never refused and compensation never
loops::

    compensation = (
        Compensation(
            failed=lambda state, reason: ShipmentFailed(reason=reason),
            rolled_back=lambda state: state.failed,
        )
        .step(
            "reserve stock",
            completed_by=ReservationRecorded,
            undoes=ReleaseStock,
            recorded=lambda state: (
                ReservationRecorded(reservation_id=state.reservation_id)
                if state.reservation_id
                else None
            ),
            undo=lambda done: fact(
                inventory_root, ReleaseStock(reservation_id=done.reservation_id)
            ),
        )
    )
    # the work cannot finish: the failed event, and the completed steps'
    # undos to send, newest first
    reaction = compensation.rollback(state, "payment declined")

Which message undoes which step is known only here, so registering a step
checks its undo's target (the owner's ruling Q10): one declared a command
(its ``(command)`` option), which its destination may refuse, is refused at
registration (:class:`UndoTargetsCommand`; decision 14.83), so no undo is
ever refused.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .error_codes import codes
from .errors import ClientError
from .proto.io.angzarr.v1 import options_pb2
from .router.process_manager import Reaction


def _full_name(message: Any) -> str:
    """The full name of a protobuf message class or descriptor."""
    return getattr(message, "DESCRIPTOR", message).full_name


def _is_command(message: Any) -> bool:
    """Whether ``message`` (a protobuf message class or descriptor) is
    declared a command (its ``(command)`` option), which may be refused, not
    a fact (its ``(fact)`` option; decision 14.119)."""
    options = getattr(message, "DESCRIPTOR", message).GetOptions()
    return options.HasExtension(options_pb2.command)


class UndoTargetsCommand(ClientError):
    """A step whose undo targets a command, which its destination may
    refuse: refused when the step is registered (decision 14.83), so no undo
    is ever refused. Its code, ``UNDO_TARGETS_COMMAND``, and its details, the
    step's name and the command's full name; never English."""

    def __init__(self, step: str, command: str) -> None:
        self.step = step
        self.command = command
        super().__init__(
            codes.UNDO_TARGETS_COMMAND, details={"step": step, "command": command}
        )


@dataclass(frozen=True)
class _Step:
    name: str
    completed_by: type
    recorded: Callable[[Any], Any]
    undo: Callable[[Any], Any]


class Compensation:
    """A process manager's steps, each with its undo, and the answer that
    rolls it back.

    ``failed(state, reason)`` builds a rollback's failed event, whose fold
    marks the state rolled back, which ``rolled_back(state)`` reads."""

    def __init__(
        self,
        *,
        failed: Callable[[Any, Any], Any],
        rolled_back: Callable[[Any], bool],
    ) -> None:
        self._failed = failed
        self._rolled_back = rolled_back
        self._steps: list[_Step] = []

    def step(
        self,
        name: str,
        *,
        completed_by: type,
        undoes: Any,
        recorded: Callable[[Any], Any],
        undo: Callable[[Any], Any],
    ) -> Compensation:
        """Register the step ``name`` after those registered (a rollback
        undoes it before them): ``recorded(state)`` reads from the state the
        PM's event (a ``completed_by``) that recorded it done, or None while
        it is not; ``undo(event)`` builds from that event the output sending
        its undo, ``undoes`` (a protobuf message class) to the step's
        destination. Raises :class:`UndoTargetsCommand` when ``undoes`` is
        declared a command, which may be refused (decision 14.83)."""
        if _is_command(undoes):
            raise UndoTargetsCommand(name, _full_name(undoes))
        self._steps.append(_Step(name, completed_by, recorded, undo))
        return self

    def rollback(self, state: Any, reason: Any) -> Reaction:
        """The rollback of ``state`` for ``reason``: the failed event alone,
        and the undo of each step the state records done, newest first (the
        reverse of their registration). One call's answer, from React or
        ReactToRefusal alike."""
        outputs = []
        for step in reversed(self._steps):
            done = step.recorded(state)
            if done is not None:
                outputs.append(step.undo(done))
        return Reaction(events=[self._failed(state, reason)], outputs=outputs)

    def reply(self, state: Any, reply: Any) -> Reaction:
        """The answer recording ``reply``, the PM's event that records a step
        done: that event, sending nothing, or, once ``state`` has rolled back
        (a step that completed after the rollback), that event and at once
        its step's undo."""
        outputs = []
        if self._rolled_back(state):
            for step in self._steps:
                if type(reply) is step.completed_by:
                    outputs.append(step.undo(reply))
                    break
        return Reaction(events=[reply], outputs=outputs)
