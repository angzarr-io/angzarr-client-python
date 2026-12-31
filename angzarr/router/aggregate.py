"""An aggregate's dispatch: ``CommandHandlerService.Handle`` (a command) and
``Record`` (a fact; two verbs, decision 14.121), over the component
contract's messages (``io.angzarr.component.v1``, decision 14.118).

The router routes the input by type URL in its verb's own table, before the
state is rebuilt (an unknown command reports
``ANGZARR_REASON_UNKNOWN_COMMAND_TYPE``, not whatever the rebuild would
surface); folds the starting state and every page of the history it is
given; runs the handler and every continuation of its :class:`Emit`, as one
decision (decision 14.104), each step's events folded in, seen as they will
be persisted, before the next runs; and answers OK (decision 14.124):
accepted, with the events (payloads only, in order; the coordinator wraps
and stamps them) and the state after them, or refused, with the command's
typed refusal (:class:`~.errors.Refused`). Either carries the build version.
Every outcome with no business answer is a :class:`~.errors.CodedError`.

It never upcasts (14.39), loads a snapshot (14.40), admits, deduplicates,
judges an expected sequence or a conflict (14.122), or guards an envelope
(14.42), but for two things that business code must never be handed: an input
on an edition, and one whose ``(root)`` field names another stream than the one
it was sent to (component-options.md section 15). An AGGREGATE_HANDLES
command's window is handed to its handler as
:attr:`~.context.CommandContext.window`. An aggregate that declares no state
(a :class:`Rebuilder` with no factory) answers none.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from google.protobuf import any_pb2
from google.protobuf.message import Message

from ..proto.io.angzarr.component.v1 import command_handler_pb2 as cpb
from ..proto.io.angzarr.v1 import types_pb2
from .calls import HandleCall, History, RecordCall
from .context import (
    Applier,
    CommandContext,
    Live,
    PageContext,
    as_any,
    call,
    call_input,
    command_context,
    emitted_pages,
    fact_context,
    fold,
    known_edition,
    readable,
    readable_history,
    start_state,
    type_name,
)
from .errors import (
    FOLD_FAILED,
    FOLD_FAILED_EMITTED,
    NO_FACT_HANDLER,
    UNKNOWN_COMMAND_TYPE,
    CodedError,
    Refused,
    pack,
    unknown_type,
)
from .plain import answer_of, no_list_function, no_list_of, plain_function
from .root import check_stream
from .times import to_timestamp

# A continuation step: run on the state with every earlier event of the
# decision folded in, it answers an Emit (or a list of events) of its own.
Step = Callable[[object, CommandContext], object]


@dataclass
class Emit:
    """What a command or fact handler returns (decision 14.104): events
    (messages or Anys), applied in order, and optionally a continuation
    (``then``) run on the state with them folded in, which returns an Emit
    of its own, and so on. All of it is ONE decision: a refusal from the
    handler or any step refuses it all, a bug fails it all, and what is
    accepted is every step's events, in order, as one list. There is no
    step cap. A handler may return a plain list of events (no
    continuation) or None (nothing)."""

    events: list = field(default_factory=list)
    then: Step | None = None

    @classmethod
    def of(cls, *events) -> Emit:
        """These events, in order, and no continuation."""
        return cls(list(events))


def end_stream() -> types_pb2.StreamEnded:
    """What a handler answers last to end its stream: it keeps its events, its
    handlers are told, and it takes no other command or fact. It is not
    reopened. An event after it is the handler's bug, and nothing is
    recorded."""
    return types_pb2.StreamEnded()


class NotIdempotent(AssertionError):
    """Why a step is not idempotent on its own result
    (:meth:`AggregateDispatch.check_step_idempotent`): a run of it failed
    (``failed``, the coded error), or, run again on the state its own events
    produce, it emitted these events (``emitted``, packed) or it emitted
    nothing but continued (``continued``)."""

    def __init__(
        self,
        *,
        failed: CodedError | None = None,
        emitted: list[any_pb2.Any] | None = None,
        continued: bool = False,
    ) -> None:
        self.failed = failed
        self.emitted = list(emitted or [])
        self.continued = continued
        if failed is not None:
            text = f"a run of the step failed: {failed}"
        elif self.emitted:
            urls = ", ".join(event.type_url for event in self.emitted)
            text = f"run again on its own result, the step emitted {urls}"
        else:
            text = "run again on its own result, the step continued"
        super().__init__(text)


def _packed(step: Step) -> Step:
    """``step`` whose answer is an Emit of packed events. Part of the step, so
    that a generator runs, and what is no message fails, as business code."""

    def run(state, ctx) -> Emit:
        emit = _emit(answer_of(step, state, ctx))
        return Emit([as_any(event) for event in emit.events], emit.then)

    return run


def _emit(answer) -> Emit:
    if isinstance(answer, Emit):
        return answer
    if answer is None:
        return Emit()
    if isinstance(answer, Iterable) and not isinstance(answer, (str, bytes)):
        return Emit(list(answer))
    return Emit([answer])


@dataclass
class Rebuilder:
    """How events fold into a component's state: the state message's
    factory and one applier per fully-qualified event type. The state's
    codec is the state message's own protobuf encoding: a delivered starting
    state is decoded into it, and every answer carries it packed (decision
    14.12). With no factory it is an aggregate's that declares no state: its
    handlers are handed None, and its answers carry none (14.170)."""

    factory: Callable[[], object] = lambda: None
    appliers: dict[str, Applier] = field(default_factory=dict)

    def __post_init__(self) -> None:
        no_list_function(self.factory)

    def apply(
        self, full_name: str, thunk: Callable[[object, any_pb2.Any], None]
    ) -> Rebuilder:
        """Register an applier ``(state, event)`` for one event type."""
        no_list_function(thunk)
        self.appliers[full_name] = lambda state, event, _ctx: no_list_of(
            thunk, state, event
        )
        return self

    def apply_with_context(self, full_name: str, thunk: Applier) -> Rebuilder:
        """Register an applier ``(state, event, PageContext)`` for one event
        type: it also reads the event's book cover, sequence and meta."""
        self.appliers[full_name] = no_list_function(thunk)
        return self

    def rebuild(self, history: History):
        """The state ``history`` folds to: its live starting state, else fresh
        state, then every live page in order (:class:`~.context.Live`)."""
        live = Live.of(history)
        state = start_state(self.factory, live.snapshot)
        fold(state, live.pages, history.cover, self.appliers, FOLD_FAILED)
        return state

    def apply_emitted(self, state, events, cover, next_seq: int, meta) -> None:
        """Fold ``events`` a handler answered into ``state``, each seen as it
        will be persisted (:func:`~.context.emitted_pages`); a failure is
        ``ANGZARR_REASON_FOLD_FAILED_EMITTED``."""
        pages = emitted_pages(events, next_seq, meta)
        fold(state, pages, cover, self.appliers, FOLD_FAILED_EMITTED)


# Business code's shapes. ``state`` is the rebuilt state message.
#   command:  (cmd Any, state, CommandContext) -> Emit | list | None,
#             or raises Refused
#   fact:     (fact Any, state, CommandContext) -> Emit | list | None
CommandThunk = Callable[[any_pb2.Any, object, CommandContext], object]
FactThunk = Callable[[any_pb2.Any, object, CommandContext], object]


@dataclass
class AggregateDispatch:
    """One aggregate's dispatch table: its name, its aggregate, its
    rebuilder, its command and fact handlers by fully-qualified type, and
    the build version it reports."""

    name: str
    aggregate: str
    rebuilder: Rebuilder
    commands: dict[str, CommandThunk] = field(default_factory=dict)
    facts: dict[str, FactThunk] = field(default_factory=dict)
    program_version: str = ""

    kind = types_pb2.COMPONENT_KIND_AGGREGATE

    def on_command(self, full_name: str, thunk: CommandThunk) -> AggregateDispatch:
        """Register the handler of one command type: it answers an
        :class:`Emit` or raises the command's typed
        :class:`~.errors.Refused`."""
        self.commands[full_name] = plain_function(thunk)
        return self

    def on_fact(self, full_name: str, thunk: FactThunk) -> AggregateDispatch:
        """Register the handler of one fact type: it records the fact
        (typically as its first event, possibly with events that flag it).
        A fact is never refused: a refusal raised by its handling is a bug
        whose cause is the refusal's key."""
        self.facts[full_name] = plain_function(thunk)
        return self

    def with_program_version(self, version: str) -> AggregateDispatch:
        """Set the build version reported on every answer."""
        self.program_version = version
        return self

    def handle(self, delivery: HandleCall) -> cpb.HandleResponse:
        """``CommandHandlerService.Handle``: accepted with the events and the
        state after them, or refused with the typed refusal."""
        book = delivery.command
        thunk = self._routed(self.commands, UNKNOWN_COMMAND_TYPE, book, delivery)
        for page in delivery.window:
            readable(page.serialization, page.event.type_url)
        ctx = command_context(delivery)
        answer, state = self._decide(thunk, book.page.payload, delivery, ctx)
        response = cpb.HandleResponse(program_version=self.program_version)
        if isinstance(answer, Refused):
            response.refused.CopyFrom(answer.packed)
        else:
            response.accepted.CopyFrom(_accepted(answer, state))
        return response

    def record(self, delivery: RecordCall) -> cpb.RecordResponse:
        """``CommandHandlerService.Record``: as :meth:`handle` for a fact,
        answering accepted only: a refusal is a bug."""
        book = delivery.fact
        thunk = self._routed(self.facts, NO_FACT_HANDLER, book, delivery)
        ctx = fact_context(delivery)
        answer, state = self._decide(thunk, book.page.payload, delivery, ctx)
        if isinstance(answer, Refused):
            raise answer.as_bug()
        return cpb.RecordResponse(
            accepted=_accepted(answer, state), program_version=self.program_version
        )

    def _routed(self, table: dict, unknown: str, book, delivery):
        """The handler in ``table`` of ``book``'s input, once ``delivery`` is one
        business code may be handed: on no edition, in a format this library
        reads, and on the stream its root field names."""
        known_edition(book.cover)
        payload = book.page.payload
        thunk = table.get(type_name(payload.type_url))
        if thunk is None:
            raise unknown_type(unknown, payload.type_url)
        readable(book.page.serialization, payload.type_url)
        readable_history(delivery.history)
        kind = "command" if table is self.commands else "fact"
        check_stream(self.aggregate, kind, payload, book.cover)
        return thunk

    def check_step_idempotent(self, state, ctx: CommandContext, step: Step) -> None:
        """The client library's step-idempotence test helper (decision
        14.104), for a command's step and a fact's alike (both answer an
        :class:`Emit`): runs ``step`` on ``state``, folds its own events into
        a copy, and runs it again there. Idempotent when the second run
        emits nothing and continues nowhere; otherwise raises
        :class:`NotIdempotent` naming the events the second run emitted,
        that it continued, or a run's failure. ``state`` is not changed."""
        page = PageContext(ctx.cover)
        step = _packed(step)
        try:
            first = call(page, step, state, ctx)
            after = copy.deepcopy(state)
            at = to_timestamp(ctx.recorded_at)
            meta = ctx.event_meta(self.program_version, at)
            self.rebuilder.apply_emitted(
                after, first.events, ctx.cover, ctx.next_sequence, meta
            )
            again = call(page, step, after, ctx)
        except CodedError as failed:
            raise NotIdempotent(failed=failed) from None
        if again.events:
            raise NotIdempotent(emitted=again.events)
        if again.then is not None:
            raise NotIdempotent(continued=True)

    def _decide(self, thunk, payload, delivery, ctx: CommandContext):
        """Rebuild the state, then run ``thunk`` and its Emit to its end as
        one decision. Answers (every step's events, or the Refused of the
        step that refused) beside the state with every accepted event
        folded in."""
        state = self.rebuilder.rebuild(delivery.history)
        cover = delivery.history.cover or ctx.cover
        meta = ctx.event_meta(self.program_version, delivery.recorded_at)
        page = PageContext(ctx.cover)
        answered: list[any_pb2.Any] = []
        step: Step = lambda state, ctx: answer_of(thunk, payload, state, ctx)
        while True:
            answer = call_input(ctx.arm, page, _packed(step), state, ctx)
            if isinstance(answer, Refused):
                return answer, state
            at = ctx.next_sequence + len(answered)
            self.rebuilder.apply_emitted(state, answer.events, cover, at, meta)
            answered.extend(answer.events)
            if answer.then is None:
                return answered, state
            step = answer.then


def _accepted(events, state) -> cpb.Accepted:
    """The accepted answer: ``events``, and ``state`` after them unless the
    aggregate declares none."""
    accepted = cpb.Accepted(events=events)
    if isinstance(state, Message):
        accepted.state.CopyFrom(pack(state))
    return accepted
