"""A policy's dispatch: ``PolicyService.React`` and ``HandleRefusal``
(angzarr-project docs/design/policies.md).

A policy holds no state and rebuilds nothing. Its source is the aggregate of
the events it names (``input_aggregates``), each event registered with the
aggregate that records it. React is handed one event at a time
(handler-contract.md section 9.1): an event of a declared type answers its
outputs, any other nothing (C-0051), but for the delete and the end of a stream,
which a policy with no answer for them fails on
(:func:`~.context.unwritten`). An output (``Output``) is the destination
stream's root, in its Cover, the payload in the arm of its kind, a command or a
fact (decisions 14.78 and 14.91), built with :func:`command` and :func:`fact`,
and its cause: the router names the handed event, by its sequence, so derived
ids and the refusal path work. Everything else (its aggregate, identity,
correlation and provenance) is the coordinator's, which also checks every
output (decision 14.42). The router passes the outputs through as business
code returned them, in order.

Refusals take ONE path through ONE callback per policy (decision 14.89,
:meth:`PolicyDispatch.on_refused`): it takes the refused command's payload,
the destination's typed refusal and a :class:`RefusalContext`, the event it
reacted to among it, and answers one fact, which goes back to the aggregate
whose event led to the command, or nothing (policies.md section 3). A policy
with no callback answers ``ANGZARR_REASON_NO_REFUSAL_HANDLER``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import KW_ONLY, dataclass, field
from uuid import UUID

from google.protobuf import any_pb2
from google.protobuf.message import Message

from ..proto.io.angzarr.component.v1 import policy_pb2 as cpb
from ..proto.io.angzarr.v1 import reason_args, types_pb2
from .alarm import Alarm, CancelledAlarm
from .calls import EventCall, field_of
from .context import (
    PageContext,
    as_any,
    call,
    known_edition,
    page_event,
    readable,
    type_name,
    unwritten,
    written,
)
from .errors import COMPENSATION_NO_FACT, NO_REFUSAL_HANDLER, CodedError
from .event_context import PolicyContext, StreamRoot
from .plain import answer_of, plain_function
from .plain import refusal as refusal_of

# Business code's shapes:
#   event:    (event Any, PolicyContext) -> iterable of Output, Alarm and
#             CancelledAlarm
#   refused:  (command Any, refusal Any, RefusalContext) -> a fact | None
PolicyEventThunk = Callable[[any_pb2.Any, PolicyContext], Iterable]
RefusalThunk = Callable[[any_pb2.Any, any_pb2.Any, "RefusalContext"], object]


# A destination stream's root, as an author has it; None is left for the
# coordinator to refuse.
Root = StreamRoot | UUID | types_pb2.UUID | None


def _to(root: Root, output: cpb.Output) -> cpb.Output:
    """``output`` for the stream rooted at ``root``."""
    if isinstance(root, StreamRoot):
        root = root.uuid
    if isinstance(root, UUID):
        root = types_pb2.UUID(value=root.bytes)
    if root is not None:
        output.cover.root.CopyFrom(root)
    return output


def command(root: Root, payload) -> cpb.Output:
    """A command for the destination stream rooted at ``root``: an Output in
    the command arm (decision 14.91). Its cause is the router's to name."""
    return _to(root, cpb.Output(command=as_any(payload)))


def fact(root: Root, payload) -> cpb.Output:
    """A fact for the destination stream rooted at ``root``: an Output in
    the fact arm (decision 14.91). Its cause is the router's to name."""
    return _to(root, cpb.Output(fact=as_any(payload)))


def caused_by(outputs: Iterable, cause: types_pb2.Sequence) -> list[cpb.Output]:
    """``outputs``, each naming ``cause`` as the handed event that caused it
    (policies.md §1): what its derived id and its produced provenance name.
    Business code never names a cause: the router names the event it
    handed the handler."""
    named = []
    for output in outputs or ():
        if isinstance(output, (Alarm, CancelledAlarm)):
            output = output.output()
        copy = cpb.Output()
        copy.CopyFrom(output)
        copy.cause.CopyFrom(cause)
        named.append(copy)
    return named


@dataclass(frozen=True)
class RefusalContext:
    """What an event handler's one refusal callback is handed beside the
    refused command's payload and its refusal: the full context, read-only
    (decision 46, Q1). ``trigger`` is the context of the event the handler
    reacted to (the one the refused command's provenance names), as the handler
    had it; ``command`` the refused command exactly as it was sent
    (its cover, provenance and identity); ``event`` that event itself, whole
    and packed, a StreamDeleted once its stream was deleted, None where the
    refusal carries none."""

    trigger: PolicyContext
    command: types_pb2.CommandBook
    event: any_pb2.Any | None = None


def trigger_page(trigger: types_pb2.EventBook, command_book: types_pb2.CommandBook):
    """The page of ``trigger`` that caused ``command_book``: the one at the
    sequence its produced provenance names, else the book's first; None for
    a book with no page."""
    page = command_book.page
    cause = None
    if page.WhichOneof("provenance") == "produced":
        causation = field_of(page.produced, "causation")
        if causation is not None:
            cause = field_of(causation, "sequence")
    for candidate in trigger.pages:
        if cause is not None and candidate.sequence == cause:
            return candidate
    return trigger.pages[0] if trigger.pages else None


def refused_event(
    refused: types_pb2.RefusedCommand,
) -> tuple[PageContext, any_pb2.Any | None]:
    """The event that led to the refused command, and its place; None where the
    refusal carries none (the router guards no envelope)."""
    trigger = field_of(refused, "trigger")
    page = trigger_page(trigger, refused.command) if trigger is not None else None
    cover = field_of(trigger, "cover") if trigger is not None else None
    place = PageContext(cover) if page is None else PageContext.of(cover, page)
    return place, page_event(page) if page is not None else None


def refused_parts(
    refused: types_pb2.RefusedCommand,
) -> tuple[any_pb2.Any, any_pb2.Any]:
    """A RefusedCommand's command and its typed refusal, once business code may
    be handed both and the event that led to them: on no edition, and in a
    format this library reads."""
    known_edition(refused.command.cover, refused.trigger.cover)
    command, refusal = refused.command.page.payload, refused.refusal
    readable(refused.command.page.serialization, command.type_url)
    readable(refused.serialization, refusal.type_url)
    for page in refused.trigger.pages:
        readable(page.serialization, page.event.type_url)
    return command, refusal


def no_refusal_handler(payload: any_pb2.Any) -> CodedError:
    """``ANGZARR_REASON_NO_REFUSAL_HANDLER`` of an event handler with no
    refusal callback, naming the refused command's type URL (C-0670)."""
    return CodedError(
        NO_REFUSAL_HANDLER, extras={reason_args.COMMAND_TYPE: payload.type_url}
    )


def compensation_of(function: Callable, answer) -> any_pb2.Any | None:
    """What ``function`` answers to a refusal, packed: one fact's message, or
    none. It goes to the stream that led to the refused command, so what
    :func:`command`, :func:`fact` and an alarm make, which name a stream, is
    none: ``COMPENSATION_NO_FACT``, as for anything else."""
    if answer is None:
        return None
    if isinstance(answer, Message):
        packed = as_any(answer)
        if type_name(packed.type_url) != cpb.Output.DESCRIPTOR.full_name:
            return packed
    raise refusal_of(COMPENSATION_NO_FACT, function)


@dataclass
class PolicyDispatch:
    """One policy's dispatch table: its name, its sources (the aggregates of
    the events it names, each once, in the order first named), the commands
    and facts it declares it sends, its event handlers by fully-qualified type
    and its one refusal callback."""

    name: str
    _: KW_ONLY
    input_aggregates: list[str] = field(default_factory=list)
    sends: list[str] = field(default_factory=list)
    events: dict[str, PolicyEventThunk] = field(default_factory=dict)
    refused: RefusalThunk | None = None
    program_version: str = ""

    kind = types_pb2.COMPONENT_KIND_POLICY

    def on_event(
        self, aggregate: str, full_name: str, thunk: PolicyEventThunk
    ) -> PolicyDispatch:
        """Register the reaction ``(event, PolicyContext)`` to an event type
        that ``aggregate`` records, which makes ``aggregate`` one of its
        sources. It answers its outputs: commands and facts
        (:func:`command`, :func:`fact`) and alarms (:func:`~.alarm.alarm`,
        :func:`~.alarm.cancel_alarm`)."""
        plain_function(thunk)
        if aggregate not in self.input_aggregates:
            self.input_aggregates.append(aggregate)
        self.events[full_name] = thunk
        return self

    def sending(self, *full_names: str) -> PolicyDispatch:
        """Declare commands and facts it sends, by full name, beside those
        declared already: its descriptor's ``sends`` (decision 14.126). The
        coordinator refuses any other output (ANGZARR_REASON_UNDECLARED_OUTPUT)."""
        self.sends.extend(full_names)
        return self

    def on_refused(self, thunk: RefusalThunk) -> PolicyDispatch:
        """Register the policy's ONE refusal callback ``(command, refusal,
        RefusalContext)`` (decision 14.89), replacing any earlier one: every
        refusal of a command it sent reaches it, and it answers one fact
        for the aggregate whose event led to the command, or None."""
        self.refused = plain_function(thunk)
        return self

    def with_program_version(self, version: str) -> PolicyDispatch:
        """Set the build version the policy describes itself with."""
        self.program_version = version
        return self

    def react(self, call_: EventCall) -> cpb.ReactResponse:
        """``PolicyService.React``, one event of it: its outputs, each naming
        it as their cause, as business code returned them, commands and facts
        in order (decision 14.69); none for an undeclared event type. The
        answer names the event by its sequence."""
        known_edition(call_.cover)
        page = call_.event
        ctx = PageContext.of(call_.cover, page)
        response = cpb.ReactResponse(sequence=ctx.sequence)
        event = page_event(page)
        if event is None:
            return response
        thunk = self.events.get(type_name(event.type_url))
        if thunk is None:
            missing = unwritten(event)
            if missing is not None:
                raise missing
            return response
        readable(page.serialization, event.type_url)

        def reaction() -> list[cpb.Output]:
            return caused_by(
                answer_of(thunk, event, PolicyContext.of(ctx)), ctx.sequence
            )

        response.outputs.extend(call(ctx, written(event, reaction)))
        return response

    def handle_refusal(
        self, refused: types_pb2.RefusedCommand
    ) -> cpb.HandleRefusalResponse:
        """``PolicyService.HandleRefusal``: the one refusal callback run on the
        refused command's payload and the destination's refusal, answering the
        one fact it returns, or none. A failing callback, or a refusal it
        raises, is a policy bug. With no callback,
        ``ANGZARR_REASON_NO_REFUSAL_HANDLER`` naming the refused command's
        type URL (C-0670)."""
        payload, refusal = refused_parts(refused)
        if self.refused is None:
            raise no_refusal_handler(payload)
        place, event = refused_event(refused)
        context = RefusalContext(PolicyContext.of(place), refused.command, event)

        def compensation():
            answer = answer_of(self.refused, payload, refusal, context)
            return compensation_of(self.refused, answer)

        fact = call(place, compensation)
        return cpb.HandleRefusalResponse(compensation=fact)
