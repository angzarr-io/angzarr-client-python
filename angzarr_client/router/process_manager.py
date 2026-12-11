"""A process manager's dispatch: an event handler with its own state and its
own stream (decision 14.118; angzarr-project docs/design/process-managers.md),
on ``ProcessManagerService``: ``React`` to one source stream's book of
events, ``ReactToRefusal`` to one refusal of a command it sent, each
answering the process manager's own events (each with its cause), its state
with them folded in, and the commands and facts it sends.

A process manager handles events only, from one or more source aggregates,
and never takes a command or a fact. Its state is rebuilt from its own
stream (the request's ``history``) as an aggregate's is (:class:`Rebuilder`).
Each page of a declared event type runs its handler on the state with every
earlier page's events folded in, and answers a :class:`Reaction`: its own
events and its outputs; a page of an undeclared type answers nothing. Each
event and each output names the handed event that caused it.

Its one refusal callback (:meth:`ProcessManagerDispatch.on_refused`) is
handed the refused command's payload, the destination's typed refusal, the
instance's state and a :class:`~.policy.RefusalContext`, and answers as
React does (the owner's ruling Q3, 2026-12-09): its events and outputs name
the trigger event. One with no callback answers
``ANGZARR_REASON_NO_REFUSAL_HANDLER``.

Which instance an event belongs to, whether it may start one, its outbox,
deduplication and the stamping of its events and outputs are the
coordinator's (decision 14.42): the router folds and dispatches.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from google.protobuf import any_pb2

from ..proto.io.angzarr.component.v1 import process_manager_pb2 as cpb
from ..proto.io.angzarr.v1 import types_pb2
from .aggregate import Rebuilder
from .context import (
    PageContext,
    as_any,
    call,
    field_of,
    next_sequence,
    page_event,
    type_name,
)
from .errors import pack
from .policy import RefusalContext, caused_by, no_refusal_handler, refused_parts


@dataclass
class Reaction:
    """What a process manager's handler answers for one event, or its
    refusal callback for one refusal: its own events (messages or Anys), in
    order, for its own stream, and the commands and facts it sends, built
    with :func:`~.policy.command` and :func:`~.policy.fact` (the router
    names their cause)."""

    events: list = field(default_factory=list)
    outputs: list = field(default_factory=list)


# Business code's shapes. ``state`` is the instance's rebuilt state.
#   event:    (event Any, state, PageContext of it) -> Reaction
#   refused:  (command Any, refusal Any, state, RefusalContext) -> Reaction
PmEventThunk = Callable[[any_pb2.Any, object, PageContext], Reaction]
PmRefusalThunk = Callable[[any_pb2.Any, any_pb2.Any, object, RefusalContext], Reaction]


def _reaction(answer) -> Reaction:
    return Reaction() if answer is None else answer


@dataclass
class _Answering:
    """A process manager's answer as it is built: the state with its events
    folded in, its events so far and its outputs so far."""

    state: object
    events: list = field(default_factory=list)
    outputs: list = field(default_factory=list)


@dataclass
class ProcessManagerDispatch:
    """One process manager's dispatch table: its name, the aggregate of its
    own stream, its state's rebuilder, its event handlers by fully-qualified
    type (of any of its source aggregates), its one refusal callback and the
    build version it reports."""

    name: str
    aggregate: str
    rebuilder: Rebuilder
    events: dict[str, PmEventThunk] = field(default_factory=dict)
    input_aggregates: list[str] = field(default_factory=list)
    sends: list[str] = field(default_factory=list)
    refused: PmRefusalThunk | None = None
    rules_version: str = ""

    kind = types_pb2.COMPONENT_KIND_PROCESS_MANAGER

    def on_event(
        self, aggregate: str, full_name: str, thunk: PmEventThunk
    ) -> ProcessManagerDispatch:
        """Register the reaction ``(event, state, PageContext)`` to an event
        type that ``aggregate`` records, which makes ``aggregate`` one of its
        sources: it answers a :class:`Reaction`."""
        if aggregate not in self.input_aggregates:
            self.input_aggregates.append(aggregate)
        self.events[full_name] = thunk
        return self

    def sending(self, *full_names: str) -> ProcessManagerDispatch:
        """Declare commands and facts it sends, by full name: its
        descriptor's ``sends`` (decision 14.126)."""
        self.sends.extend(full_names)
        return self

    def on_refused(self, thunk: PmRefusalThunk) -> ProcessManagerDispatch:
        """Register the process manager's ONE refusal callback ``(command,
        refusal, state, RefusalContext)``, replacing any earlier one."""
        self.refused = thunk
        return self

    def with_rules_version(self, version: str) -> ProcessManagerDispatch:
        """Set the build version reported on every answer."""
        self.rules_version = version
        return self

    def react(self, request: cpb.ProcessManagerRequest) -> cpb.ProcessManagerResponse:
        """``ProcessManagerService.React``: rebuild the instance's state from
        its stream, then run each page of the handed book whose type it
        declares, in order, each on the state with the earlier pages' events
        folded in; answer every page's events and outputs, in order, each
        naming its page. An undeclared type or a meta-event answers nothing.
        A failing handler fails the whole book."""
        history = field_of(request, "history")
        answering = _Answering(self.rebuilder.rebuild(history))
        book = field_of(request, "events")
        if book is None:
            return self._answer(answering)
        cover = field_of(book, "cover")
        recorded_at = field_of(request, "recorded_at")
        for page in book.pages:
            event = page_event(page)
            if event is None:
                continue
            thunk = self.events.get(type_name(event.type_url))
            if thunk is None:
                continue
            ctx = PageContext.of(cover, page)
            reaction = _reaction(call(ctx, thunk, event, answering.state, ctx))
            self._take(answering, reaction, ctx, history, recorded_at)
        return self._answer(answering)

    def react_to_refusal(
        self, request: cpb.ProcessManagerReactToRefusalRequest
    ) -> cpb.ProcessManagerResponse:
        """``ProcessManagerService.ReactToRefusal``: rebuild the instance's
        state, then run the one refusal callback on the refused command's
        payload and the destination's refusal; answer as React does, its
        events and outputs naming the trigger event (the one the refused
        command's provenance names). With no callback,
        ``ANGZARR_REASON_NO_REFUSAL_HANDLER`` naming the refused command's
        type URL."""
        payload, refusal, context = refused_parts(request.refused)
        if self.refused is None:
            raise no_refusal_handler(payload)
        history = field_of(request, "history")
        answering = _Answering(self.rebuilder.rebuild(history))
        trigger = context.trigger
        reaction = _reaction(
            call(trigger, self.refused, payload, refusal, answering.state, context)
        )
        self._take(
            answering, reaction, trigger, history, field_of(request, "recorded_at")
        )
        return self._answer(answering)

    def _take(
        self,
        answering: _Answering,
        reaction: Reaction,
        trigger: PageContext,
        history,
        recorded_at,
    ) -> None:
        """Fold ``reaction``'s events into the state, each seen as it will be
        persisted on the instance's stream (at its sequence on from the
        history's head, with the trigger's correlation, the rules version
        and the acceptance instant it will carry), then add them and its
        outputs, each naming the trigger, to the answer."""
        events = [as_any(event) for event in reaction.events]
        meta = types_pb2.EventMeta(rules_version=self.rules_version)
        if trigger.meta is not None and trigger.meta.HasField("correlation_id"):
            meta.correlation_id.CopyFrom(trigger.meta.correlation_id)
        if recorded_at is not None:
            meta.recorded_at.CopyFrom(recorded_at)
        at = next_sequence(history) + len(answering.events)
        cover = field_of(history, "cover") if history is not None else None
        self.rebuilder.apply_emitted(answering.state, events, cover, at, meta)
        for event in events:
            answering.events.append(
                cpb.ProcessManagerEvent(event=event, cause=trigger.sequence)
            )
        answering.outputs.extend(caused_by(reaction.outputs, trigger.sequence))

    def _answer(self, answering: _Answering) -> cpb.ProcessManagerResponse:
        """The answer: the events, the state with them folded in and the
        outputs, with the rules version."""
        return cpb.ProcessManagerResponse(
            events=answering.events,
            state=pack(answering.state),
            outputs=answering.outputs,
            rules_version=self.rules_version,
        )
