"""A reactor's dispatch: ``ReactorService.Verdict``, ``React`` and
``HandleRefusal`` (angzarr-project docs/design/reactors.md).

A reactor is the event handler that acts outside. Before each act, on an event
or on the refusal of a command it sent, its coordinator asks for a verdict, which
is handed what the act would be: :class:`Deliver` to act, or :class:`Skip` where
the act was done before, with what it owed. A table with an act that has no
verdict is refused where it is used (``VERDICT_MISSING``), but for two: a reactor
declared idempotent has none, and one for the delete or the end of a stream may
be left out. Both act each time. So is one with a verdict that nobody asks
(``VERDICT_NEVER_ASKED``).

What an act answers is what a policy's reaction does (:mod:`.policy`): commands,
facts and alarms, each naming the event as its cause; on a refusal one fact, or
nothing. Its functions are plain or ``async`` ones.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import KW_ONLY, dataclass, field
from uuid import UUID

from google.protobuf import any_pb2

from ..proto.io.angzarr.component.v1 import policy_pb2
from ..proto.io.angzarr.component.v1 import reactor_pb2 as cpb
from ..proto.io.angzarr.v1 import reason_args, types_pb2
from .calls import field_of, not_whole
from .context import (
    ENDED,
    TOMBSTONE,
    PageContext,
    call,
    known_edition,
    page_event,
    readable,
    type_name,
    unwritten,
    written,
)
from .errors import (
    REACTOR_VERDICT_INVALID,
    VERDICT_MISSING,
    VERDICT_NEVER_ASKED,
    CodedError,
)
from .event_context import NO_UUID, PolicyContext, uuid_of
from .plain import (
    acted_of,
    acting_function,
    no_list_acted_of,
    no_list_function,
    refusal,
)
from .policy import (
    caused_by,
    compensation_of,
    fact,
    no_refusal_handler,
    refused_event,
    refused_parts,
)


@dataclass(frozen=True, kw_only=True)
class ReactorContext(PolicyContext):
    """What a reactor's functions read beside the event, or the refusal and its
    command: as :class:`~.event_context.PolicyContext`, of the event that led
    there; ``key``, to act outside with, the same each time this event or this
    refusal is handed to this reactor and never another's; and ``event``, the
    event itself, whole and packed: a StreamDeleted once its stream was
    deleted, None where a refusal carries none."""

    key: UUID = NO_UUID
    event: any_pb2.Any | None = None


@dataclass(frozen=True)
class Deliver:
    """The verdict to act: it is not known to be done."""


@dataclass(frozen=True)
class Skip:
    """The verdict not to act, since it was done: ``owed`` is sent in its place,
    what the act would answer. What it leaves out is lost, and nothing reports
    it."""

    owed: object = None


# Business code's shapes, plain or ``async``; each verdict answers a Deliver or a Skip.
#   act on an event:    (event Any, ReactorContext) -> iterable of outputs | None
#   its verdict:        (event Any, ReactorContext) -> Deliver | Skip
#   act on a refusal:   (command Any, refusal Any, ReactorContext) -> a fact | None
#   its verdict:        (command Any, refusal Any, ReactorContext) -> Deliver | Skip
Act = Callable[..., object]
Verdict = Callable[..., Deliver | Skip | Awaitable[Deliver | Skip]]

# The refusal of a command, among the names of events.
_REFUSAL = ""

_DELIVER = cpb.VerdictResponse(verdict=cpb.REACTOR_VERDICT_DELIVER)


@dataclass(frozen=True)
class _Cause:
    """What the functions of a reactor are handed: ``args``, the event, or the
    refused command and its refusal, and the context; and the place of the
    event."""

    page: PageContext
    args: tuple
    ctx: ReactorContext


def _key(held: types_pb2.UUID | None) -> UUID:
    """The key of a cause; one is always sent. Made up here, it would be the
    same for all."""
    key = uuid_of(held)
    if key is None:
        raise not_whole()
    return key


def _of_event(trigger: cpb.ReactorTrigger) -> _Cause:
    """What the functions for the one event of ``trigger`` are handed. Its event
    is None for a meta-event that no handler is told of."""
    book = trigger.trigger
    known_edition(book.cover)
    if len(book.pages) != 1:
        raise not_whole()
    event = page_event(book.pages[0])
    if event is not None:
        readable(book.pages[0].serialization, event.type_url)
    page = PageContext.of(field_of(book, "cover"), book.pages[0])
    ctx = ReactorContext.of(page, key=_key(field_of(trigger, "key")), event=event)
    return _Cause(page, (event,), ctx)


def _of_refusal(request: cpb.ReactorRefusal) -> _Cause:
    """What the functions for the refusal of ``request`` are handed."""
    refused = request.refusal
    command, answer = refused_parts(refused)
    page, event = refused_event(refused)
    ctx = ReactorContext.of(page, key=_key(field_of(request, "key")), event=event)
    return _Cause(page, (command, answer), ctx)


def _name(cause: _Cause) -> str:
    event = cause.ctx.event
    return "" if event is None else type_name(event.type_url)


@dataclass
class ReactorDispatch:
    """One reactor's dispatch table: its name, whether it is declared
    ``idempotent`` (every act tolerates being done again, so none has a
    verdict), its sources (the aggregates of the events it names), the commands
    and facts it declares it sends, its act and its verdict for each event by
    fully-qualified type, and those for a refusal."""

    name: str
    _: KW_ONLY
    idempotent: bool = False
    input_aggregates: list[str] = field(default_factory=list)
    sends: list[str] = field(default_factory=list)
    events: dict[str, Act] = field(default_factory=dict)
    verdicts: dict[str, Verdict] = field(default_factory=dict)
    refused: Act | None = None
    refused_verdict: Verdict | None = None
    program_version: str = ""

    kind = types_pb2.COMPONENT_KIND_REACTOR

    def on_event(
        self, aggregate: str, full_name: str, act: Act, verdict: Verdict | None = None
    ) -> ReactorDispatch:
        """Register what it does on an event type that ``aggregate`` records, and
        the ``verdict`` asked before it, both ``(event, ReactorContext)``."""
        acting_function(act)
        if verdict is None:
            self.verdicts.pop(full_name, None)
        else:
            self.verdicts[full_name] = no_list_function(verdict, acting_function)
        if aggregate not in self.input_aggregates:
            self.input_aggregates.append(aggregate)
        self.events[full_name] = act
        return self

    def on_refused(self, act: Act, verdict: Verdict | None = None) -> ReactorDispatch:
        """Register the ONE function for every refusal of a command it sent, and
        the ``verdict`` asked before it, both ``(command, refusal,
        ReactorContext)``. The first answers one fact for the stream whose event
        led to the command, or None."""
        no_list_function(act, acting_function)
        if verdict is not None:
            no_list_function(verdict, acting_function)
        self.refused_verdict = verdict
        self.refused = act
        return self

    def check(self) -> None:
        """Refuse the table, however it was filled, unless one verdict goes before
        each act that is to have one, and no other is there: asked by the router
        that is given it, and before each answer."""
        acts: dict[str, Act] = {**self.events}
        verdicts: dict[str, Verdict] = {**self.verdicts}
        if self.refused is not None:
            acts[_REFUSAL] = self.refused
        if self.refused_verdict is not None:
            verdicts[_REFUSAL] = self.refused_verdict
        for name, verdict in verdicts.items():
            if self.idempotent or name not in acts:
                raise refusal(VERDICT_NEVER_ASKED, verdict)
        for name, act in acts.items():
            if not (self.idempotent or name in verdicts or name in (TOMBSTONE, ENDED)):
                raise refusal(VERDICT_MISSING, act)

    def sending(self, *full_names: str) -> ReactorDispatch:
        """Declare commands and facts it sends, as
        :meth:`~.policy.PolicyDispatch.sending`."""
        self.sends.extend(full_names)
        return self

    def with_program_version(self, version: str) -> ReactorDispatch:
        """Set the build version the reactor describes itself with."""
        self.program_version = version
        return self

    def verdict(self, request: cpb.VerdictRequest) -> cpb.VerdictResponse:
        """``ReactorService.Verdict``: whether to act on the one event, or the
        one refusal, of ``request``. An event it does not name is skipped; an
        end of a stream with no verdict is delivered, for its act to answer."""
        self.check()
        about = request.WhichOneof("cause")
        if about == "trigger":
            return self._event_verdict(_of_event(request.trigger))
        if about == "refusal":
            return self._refusal_verdict(_of_refusal(request.refusal))
        raise not_whole()

    def _event_verdict(self, cause: _Cause) -> cpb.VerdictResponse:
        name = _name(cause)
        if name not in self.events and name not in (TOMBSTONE, ENDED):
            return self._answered(Skip(), ())
        verdict = self.verdicts.get(name)
        if verdict is None:
            return _DELIVER

        def judge() -> cpb.VerdictResponse:
            try:
                answer = no_list_acted_of(verdict, *cause.args, cause.ctx)
            except NotImplementedError:
                if name not in (TOMBSTONE, ENDED):
                    raise
                return _DELIVER
            owed = answer.owed if isinstance(answer, Skip) else None
            return self._answered(answer, caused_by(owed, cause.page.sequence))

        return call(cause.page, judge)

    def _refusal_verdict(self, cause: _Cause) -> cpb.VerdictResponse:
        if self.refused_verdict is None:
            return _DELIVER

        def judge() -> cpb.VerdictResponse:
            answer = no_list_acted_of(self.refused_verdict, *cause.args, cause.ctx)
            owed = answer.owed if isinstance(answer, Skip) else None
            sent = compensation_of(self.refused_verdict, owed)
            return self._answered(answer, () if sent is None else [fact(None, sent)])

        return call(cause.page, judge)

    def _answered(self, answer, outputs) -> cpb.VerdictResponse:
        """``answer``, a verdict, on the wire; anything else is its author's
        defect, ``ANGZARR_REASON_REACTOR_VERDICT_INVALID``."""
        if isinstance(answer, Deliver):
            return _DELIVER
        if isinstance(answer, Skip):
            return cpb.VerdictResponse(
                verdict=cpb.REACTOR_VERDICT_SKIP, outputs=outputs
            )
        none = cpb.ReactorVerdict.Name(cpb.REACTOR_VERDICT_UNSPECIFIED)
        raise CodedError(
            REACTOR_VERDICT_INVALID,
            extras={reason_args.COMPONENT: self.name, reason_args.VERDICT: none},
        )

    def react(self, trigger: cpb.ReactorTrigger) -> cpb.ReactorResponse:
        """``ReactorService.React``: the act on the one event of ``trigger``, and
        what it answers, in order; nothing for an event it does not name."""
        self.check()
        cause = _of_event(trigger)
        event = cause.ctx.event
        act = self.events.get(_name(cause))
        if act is None:
            missing = None if event is None else unwritten(event)
            if missing is not None:
                raise missing
            return cpb.ReactorResponse()

        def acted() -> list[policy_pb2.Output]:
            return caused_by(acted_of(act, event, cause.ctx), cause.page.sequence)

        return cpb.ReactorResponse(outputs=call(cause.page, written(event, acted)))

    def handle_refusal(
        self, request: cpb.ReactorRefusal
    ) -> policy_pb2.HandleRefusalResponse:
        """``ReactorService.HandleRefusal``: the act on the one refusal of
        ``request``, and the one fact it answers, or none. A reactor with no
        function for it answers ``ANGZARR_REASON_NO_REFUSAL_HANDLER``."""
        self.check()
        cause = _of_refusal(request)
        if self.refused is None:
            raise no_refusal_handler(cause.args[0])

        def compensation():
            answer = no_list_acted_of(self.refused, *cause.args, cause.ctx)
            return compensation_of(self.refused, answer)

        return policy_pb2.HandleRefusalResponse(
            compensation=call(cause.page, compensation)
        )
