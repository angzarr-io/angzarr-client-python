"""A projector's dispatch: ``ProjectorService.Project`` (decision 14.78).

It is handed one event at a time (handler-contract.md section 9.1). A fresh
projection folds the event; then an optional finisher answers what the
projector publishes (``ProjectResponse.publish``), nothing without one: the
coordinator marks the event only on this affirmative answer (decision 14.97).
The projection ends with the event: a projector's read model is its own. There
is no prior-state rebuild, no snapshot and no refusal: an event with no fold is
skipped; one whose cover names an aggregate the projector does not list is not
folded, though the finisher still runs. There is no wildcard aggregate
(decision 14.53).

The delete of a stream (a StreamDeleted) and its end (a StreamEnded) are handed
to the fold registered for that type's name; a projector with none fails on
them (:func:`~.context.unwritten`), or it would keep what was deleted and
nobody would know.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from google.protobuf import any_pb2
from google.protobuf.message import Message

from .. import _log_fields as log_fields
from ..proto.io.angzarr.component.v1 import projector_pb2 as cpb
from ..proto.io.angzarr.v1 import types_pb2
from .calls import EventCall
from .context import (
    PageContext,
    as_any,
    call,
    fold_failed,
    handling,
    known_edition,
    page_event,
    readable,
    type_name,
    unwritten,
    written,
)
from .errors import ANSWER_UNWRITTEN, FOLD_FAILED, RETRYABLE, CodedError, of_kind
from .event_context import ProjectionContext
from .plain import (
    acted_of,
    acting_function,
    no_list_acted_of,
    no_list_function,
    no_list_of,
)

_log = logging.getLogger(__name__)

# Folds an event into the projection: (projection, event Any, ProjectionContext),
# plain or ``async``.
Fold = Callable[[object, any_pb2.Any, ProjectionContext], Awaitable[None] | None]

# What the projector publishes of the event it folded:
# (projection, an EventBook of that event) -> a message | an Any | a list | None.
FinishThunk = Callable[[object, types_pb2.EventBook], object]


@dataclass
class ProjectorDispatch:
    """One projector's dispatch table: its name, its projection message's
    factory, the aggregates it reads, each named, its fold handlers by
    fully-qualified event type and its optional finisher. A table naming no
    aggregate folds every book when the router is driven directly; a host
    refuses to register it, and describe() to describe it
    (``ANGZARR_REASON_NO_INPUT_AGGREGATE``)."""

    name: str
    factory: Callable[[], object]
    aggregates: list[str] = field(default_factory=list)
    events: dict[str, Fold] = field(default_factory=dict)
    finisher: FinishThunk | None = None
    program_version: str = ""

    kind = types_pb2.COMPONENT_KIND_PROJECTOR

    def __post_init__(self) -> None:
        no_list_function(self.factory)

    def for_aggregates(self, *aggregates: str) -> ProjectorDispatch:
        """Fold only books whose cover names one of ``aggregates``."""
        self.aggregates = list(aggregates)
        return self

    def on_event(self, full_name: str, thunk: Fold) -> ProjectorDispatch:
        """Register the fold ``(projection, event, ProjectionContext)`` of one
        event type, plain or ``async``."""
        self.events[full_name] = no_list_function(thunk, acting_function)
        return self

    def finish(self, thunk: FinishThunk) -> ProjectorDispatch:
        """Register the finisher, which answers what the projector publishes
        of the event it folded, plain or ``async``. Without one it publishes nothing."""
        self.finisher = acting_function(thunk)
        return self

    def with_program_version(self, version: str) -> ProjectorDispatch:
        """Set the build version the projector describes itself with."""
        self.program_version = version
        return self

    def project(self, call_: EventCall) -> cpb.ProjectResponse:
        """``ProjectorService.Project``, one event of it: folded into a fresh
        projection (not when its aggregate is not read), then what the
        finisher publishes, none without one. The answer names the event by
        its sequence."""
        known_edition(call_.cover)
        projection = no_list_of(self.factory)
        ctx = PageContext.of(call_.cover, call_.event)
        if not self.aggregates or call_.cover.aggregate in self.aggregates:
            self._fold(projection, call_.event, ctx)
        response = cpb.ProjectResponse(sequence=ctx.sequence)
        if self.finisher is not None:
            book = types_pb2.EventBook(cover=call_.cover, pages=[call_.event])
            response.publish.extend(call(ctx, self._finished, projection, book))
        return response

    def _finished(self, projection, book) -> list:
        answer = acted_of(self.finisher, projection, book)
        if answer is None:
            return []
        if isinstance(answer, Message):
            return [as_any(answer)]
        return [as_any(one) for one in answer]

    def _fold(self, projection, page: types_pb2.EventPage, ctx: PageContext) -> None:
        """``page``'s event through the fold of its type, if there is one."""
        event = page_event(page)
        if event is None:
            return
        thunk = self.events.get(type_name(event.type_url))
        if thunk is None:
            missing = unwritten(event)
            if missing is not None:
                raise missing
            _log.warning(
                "event_without_handler",
                extra={log_fields.MESSAGE_TYPE: type_name(event.type_url)},
            )
            return
        readable(page.serialization, event.type_url)
        try:
            with handling(ctx):
                written(event, no_list_acted_of)(
                    thunk, projection, event, ProjectionContext.of(ctx)
                )
        except CodedError as failed:
            if failed.code == ANSWER_UNWRITTEN or failed.grpc in RETRYABLE:
                # Not written, or a failure that says it may pass: as it is,
                # for the event to be tried again.
                raise of_kind(failed, "event") from None
            raise fold_failed(FOLD_FAILED, projection, event, ctx, failed) from None
        except Exception as exc:  # noqa: BLE001 - the fold's cause, coded
            raise fold_failed(FOLD_FAILED, projection, event, ctx, exc) from None
