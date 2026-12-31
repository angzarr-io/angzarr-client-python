"""A projector's dispatch: ``ProjectorService.Project`` (decision 14.78).

One projection instance per delivery folds every declared event page of one
stream's run, in order; then an optional finisher packs it into the
answer's projection, payload only (``ProjectResponse.projection``): the
coordinator builds the Projection record (its cover, projector and
position) and marks the run only on this affirmative answer (decision
14.97). Without a finisher the answer carries no projection. There is no prior-state rebuild, no snapshot and no refusal: an
event with no fold is skipped; a run whose cover names an aggregate the
projector does not list folds nothing, though the finisher still runs.
There is no wildcard aggregate (decision 14.53).

A TOMBSTONE (what a purge leaves of a stream, a StreamClosed) puts the
projection back to fresh: what the run folded before it is gone. A
projector that keeps state outside its projection opts into being handed
the tombstone by registering a fold for StreamClosed's type name.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from ..proto.io.angzarr.component.v1 import projector_pb2 as cpb
from ..proto.io.angzarr.v1 import types_pb2
from .context import Applier, PageContext, call, field_of, fold, is_tombstone
from .errors import FOLD_FAILED, pack

# Packs the folded projection into the answer's payload:
# (projection, the delivered EventBook) -> message | Any.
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
    events: dict[str, Applier] = field(default_factory=dict)
    finisher: FinishThunk | None = None
    program_version: str = ""

    kind = types_pb2.COMPONENT_KIND_PROJECTOR

    def for_aggregates(self, *aggregates: str) -> ProjectorDispatch:
        """Fold only books whose cover names one of ``aggregates``."""
        self.aggregates = list(aggregates)
        return self

    def on_event(self, full_name: str, thunk: Applier) -> ProjectorDispatch:
        """Register the fold ``(projection, event, PageContext)`` of one
        event type: it reads the event's whole context, as delivered
        (decision 14.61)."""
        self.events[full_name] = thunk
        return self

    def finish(self, thunk: FinishThunk) -> ProjectorDispatch:
        """Register the finisher that packs the folded projection into the
        answer's payload. Without one the answer carries none."""
        self.finisher = thunk
        return self

    def with_program_version(self, version: str) -> ProjectorDispatch:
        """Set the build version the projector describes itself with."""
        self.program_version = version
        return self

    def project(self, request: cpb.ProjectRequest) -> cpb.ProjectResponse:
        """``ProjectorService.Project``: fold the run (nothing when its
        aggregate is not read; fresh again at each tombstone) and answer the
        finisher's projection payload, none without a finisher. It guards no envelope (decision 14.42).
        """
        book = field_of(request, "events") or types_pb2.EventBook()
        cover = field_of(book, "cover")
        projection = self.factory()
        aggregate = cover.aggregate if cover is not None else ""
        if not self.aggregates or aggregate in self.aggregates:
            run: list = []
            for page in book.pages:
                if is_tombstone(page):
                    fold(projection, run, cover, self.events, FOLD_FAILED)
                    run = []
                    projection = self.factory()
                run.append(page)
            fold(projection, run, cover, self.events, FOLD_FAILED)
        if self.finisher is None:
            return cpb.ProjectResponse()
        out = call(PageContext(cover), self.finisher, projection, book)
        return cpb.ProjectResponse(
            projection=out if hasattr(out, "type_url") else pack(out)
        )
