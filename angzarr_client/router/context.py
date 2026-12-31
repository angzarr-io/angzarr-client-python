"""What business code is handed: the context of the command or fact it
handles (:class:`CommandContext`), the place of the page it folds or reacts
to (:class:`PageContext`); and the fold every component shares (decision
14.40: the starting state, then every page given, in order)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from google.protobuf import any_pb2
from google.protobuf.message import DecodeError, Message

from ..proto.io.angzarr.v1 import reason_args, types_pb2
from .errors import (
    PERSISTED_EVENT_CORRUPT,
    CodedError,
    Refused,
    any_decode_error,
    as_cause,
    escaped,
    pack,
    type_name,
)

# An applier, or a projector's fold: (state, event Any, its PageContext).
Applier = Callable[[object, any_pb2.Any, "PageContext"], None]

# The fully-qualified name of a tombstone's event (what a purge leaves of a
# stream; types.proto, StreamClosed).
TOMBSTONE = types_pb2.StreamClosed.DESCRIPTOR.full_name


def as_any(msg) -> any_pb2.Any:
    """``msg`` itself when it is an Any, otherwise ``msg`` packed."""
    return msg if isinstance(msg, any_pb2.Any) else pack(msg)


def decode(message_type, data: bytes):
    """``data`` decoded as ``message_type``, or
    ``ANGZARR_REASON_ANY_DECODE_FAILED``."""
    msg = message_type()
    try:
        msg.ParseFromString(data)
    except DecodeError as exc:
        raise any_decode_error(message_type.DESCRIPTOR.full_name, exc) from None
    return msg


def field_of(msg, name: str):
    """``msg``'s message field ``name``, or None when it is unset."""
    return getattr(msg, name) if msg.HasField(name) else None


def sequence_at(sequence: int) -> types_pb2.Sequence:
    """The Sequence of an unsplit event at plain ``sequence``."""
    return types_pb2.Sequence(sequence=sequence)


def plain(sequence: types_pb2.Sequence | None) -> int:
    """The plain sequence of ``sequence``, 0 when unset."""
    return 0 if sequence is None else sequence.sequence


def page_event(page: types_pb2.EventPage) -> any_pb2.Any | None:
    """The aggregate event of a page: its body's ``event`` arm. A framework
    meta-event (the ``meta_event`` arm, decision 14.106) is never business
    code's, so it has none."""
    return page.event if page.WhichOneof("body") == "event" else None


def is_tombstone(page: types_pb2.EventPage) -> bool:
    """Whether ``page`` is a tombstone, a purge's StreamClosed."""
    event = page_event(page)
    return event is not None and type_name(event.type_url) == TOMBSTONE


def next_sequence(book: types_pb2.EventBook | None) -> int:
    """The next sequence of a stream, from its EventBook: the plain sequence
    of ``next_sequence``, which the framework computes on load; 0 for no
    book."""
    if book is None or not book.HasField("next_sequence"):
        return 0
    return book.next_sequence.sequence


@dataclass(frozen=True)
class Live:
    """What of a book counts as history: the part after its latest tombstone
    (a purge's). A tombstone marks that events were here once; what was
    folded before it is gone, so the stream has no prior events until one
    follows it, and a starting state older than it is gone with the rest.
    The kernel's own fold of a stream, kept so the evidence a handler is
    given agrees."""

    snapshot: types_pb2.Snapshot | None
    pages: list

    @classmethod
    def of(cls, book: types_pb2.EventBook) -> Live:
        pages = list(book.pages)
        snapshot = field_of(book, "snapshot")
        closed = [i for i, page in enumerate(pages) if is_tombstone(page)]
        if not closed:
            return cls(snapshot, pages)
        at = closed[-1]
        tombstone = plain(field_of(pages[at], "sequence"))
        if snapshot is not None and plain(field_of(snapshot, "sequence")) <= tombstone:
            snapshot = None
        return cls(snapshot, pages[at + 1 :])

    def had_events(self) -> bool:
        """Whether the stream has events (or a starting state) since its
        latest tombstone."""
        return bool(self.pages) or self.snapshot is not None


@dataclass
class CommandContext:
    """What a command or fact handler is handed beside its input and rebuilt
    state: the full angzarr context, read-only (decision 46, Q1), from the
    request the coordinator delivered.

    - ``next_sequence``: the stream's head (``EventBook.next_sequence``).
    - ``had_prior_events``: whether the history carried any (pages or a
      starting state): state factories produce non-default zero states, so
      business code cannot infer existence from state.
    - ``cover``: the input's cover (aggregate, root, edition).
    - ``arm``: ``"command"`` (Handle) or ``"fact"`` (Record; decision 14.121).
    - ``provenance``: the input's provenance as delivered (decision 14.119):
      a command's ClientProvenance (its Handling, already judged) or
      Produced; a fact's FactOrigin or Produced. None on a malformed page.
    - ``input_id``: a command's ``command_id`` or a fact's ``fact_id``.
    - ``correlation_id``: the input's correlation, as delivered.
    - ``recorded_at``: when the input was accepted (decision 14.37).
    - ``window``: an AGGREGATE_HANDLES command's window
      (``HandleRequest.window``; decision 14.122), the stream's events
      after the expected sequence its client decided against; empty at the
      head, for any other command and for a fact.
    """

    next_sequence: int = 0
    had_prior_events: bool = False
    cover: types_pb2.Cover | None = None
    arm: str = "command"
    provenance: Message | None = None
    input_id: types_pb2.UUID | None = None
    correlation_id: types_pb2.UUID | None = None
    recorded_at: object | None = None
    window: list = field(default_factory=list)

    def event_meta(self, program_version: str) -> types_pb2.EventMeta:
        """The metadata every event of this decision is stamped with
        (types.proto, EventMeta), under ``program_version``: its causation, the
        input's arm with its id and its provenance, a client's without its
        Handling, which is never persisted (decisions 14.102 and 14.127);
        its correlation; and the instant it is recorded at. The coordinator
        stamps the events it keeps with it; the router folds the decision's
        own events with it, so an applier reads at decide time what replay
        hands it."""
        meta = types_pb2.EventMeta(rules_version=program_version)
        if self.arm == "fact":
            cause = meta.fact
            if self.input_id is not None:
                cause.fact_id.CopyFrom(self.input_id)
            self._fact_provenance(cause)
        else:
            cause = meta.command
            if self.input_id is not None:
                cause.command_id.CopyFrom(self.input_id)
            self._command_provenance(cause)
        cause.SetInParent()
        if self.correlation_id is not None:
            meta.correlation_id.CopyFrom(self.correlation_id)
        if self.recorded_at is not None:
            meta.recorded_at.CopyFrom(self.recorded_at)
        return meta

    def _command_provenance(self, cause: types_pb2.CommandCause) -> None:
        if isinstance(self.provenance, types_pb2.ClientProvenance):
            cause.client.SetInParent()
        elif isinstance(self.provenance, types_pb2.Produced):
            cause.produced.CopyFrom(self.provenance)

    def _fact_provenance(self, cause: types_pb2.FactCause) -> None:
        if isinstance(self.provenance, types_pb2.FactOrigin):
            cause.external.CopyFrom(self.provenance)
        elif isinstance(self.provenance, types_pb2.Produced):
            cause.produced.CopyFrom(self.provenance)


def _over(history: types_pb2.EventBook | None) -> dict:
    return {
        "next_sequence": next_sequence(history),
        "had_prior_events": history is not None and Live.of(history).had_events(),
    }


def _provenance(page) -> Message | None:
    arm = page.WhichOneof("provenance")
    return None if arm is None else getattr(page, arm)


def command_context(request) -> CommandContext:
    """The context a command handler of ``request`` (a HandleRequest) is
    handed, from the request alone, whole."""
    book = field_of(request, "command")
    page = field_of(book, "page") if book is not None else None
    history = field_of(request, "history")
    return CommandContext(
        cover=field_of(book, "cover") if book is not None else None,
        arm="command",
        provenance=_provenance(page) if page is not None else None,
        input_id=field_of(page, "command_id") if page is not None else None,
        correlation_id=field_of(page, "correlation_id") if page is not None else None,
        recorded_at=field_of(request, "recorded_at"),
        window=list(request.window),
        **_over(history),
    )


def fact_context(request) -> CommandContext:
    """The context a fact handler of ``request`` (a RecordRequest) is handed:
    as :func:`command_context`, with the fact's provenance and ``fact_id``,
    and no window."""
    book = field_of(request, "fact")
    page = field_of(book, "page") if book is not None else None
    history = field_of(request, "history")
    return CommandContext(
        cover=field_of(book, "cover") if book is not None else None,
        arm="fact",
        provenance=_provenance(page) if page is not None else None,
        input_id=field_of(page, "fact_id") if page is not None else None,
        correlation_id=field_of(page, "correlation_id") if page is not None else None,
        recorded_at=field_of(request, "recorded_at"),
        **_over(history),
    )


@dataclass(frozen=True)
class PageContext:
    """Where the event a handler folds or reacts to sits: its book's cover
    (None when it carries none), the page's sequence (a Sequence, with its
    part when an upcast split it) and its meta (None when it carries none).
    An applier sees an event's meta as its coordinator stamps it, at decide
    time (the decision's own events, folded with
    :meth:`CommandContext.event_meta`) and on replay alike. A policy reads
    its trigger's correlation here (decision 14.36)."""

    cover: types_pb2.Cover | None = None
    sequence: types_pb2.Sequence = field(default_factory=types_pb2.Sequence)
    meta: types_pb2.EventMeta | None = None

    @classmethod
    def of(
        cls, cover: types_pb2.Cover | None, page: types_pb2.EventPage
    ) -> PageContext:
        """The context of ``page``, a page of a book with ``cover``."""
        sequence = types_pb2.Sequence()
        if page.HasField("sequence"):
            sequence.CopyFrom(page.sequence)
        return cls(cover, sequence, field_of(page, "meta"))


_CURRENT_PAGE: ContextVar[PageContext | None] = ContextVar(
    "angzarr_router_current_page", default=None
)


@contextmanager
def handling(ctx: PageContext) -> Iterator[None]:
    """Make ``ctx`` the running handler's page context."""
    token = _CURRENT_PAGE.set(ctx)
    try:
        yield
    finally:
        _CURRENT_PAGE.reset(token)


def current_page() -> PageContext:
    """The page context of the handler running in this context. Raises
    RuntimeError outside a dispatch."""
    ctx = _CURRENT_PAGE.get()
    if ctx is None:
        raise RuntimeError("no angzarr dispatch is being handled here")
    return ctx


def current_cover() -> types_pb2.Cover:
    """The cover of the book the running handler handles. Raises
    RuntimeError outside a dispatch or when that book carries no cover."""
    cover = current_page().cover
    if cover is None:
        raise RuntimeError("the book being handled carries no cover")
    return cover


def state_type_url(state: Message) -> str:
    return "/" + state.DESCRIPTOR.full_name


def start_state(factory: Callable[[], Message], snapshot) -> Message:
    """A fresh state, holding the delivered starting state when there is one
    (the snapshot the coordinator chose, decision 14.40)."""
    state = factory()
    if snapshot is not None and snapshot.HasField("state"):
        try:
            state.ParseFromString(snapshot.state.value)
        except DecodeError:
            raise CodedError(
                PERSISTED_EVENT_CORRUPT,
                extras={reason_args.TYPE_URL: snapshot.state.type_url},
            ) from None
    return state


def fold(state, pages, cover, appliers: dict[str, Applier], code: str) -> None:
    """Fold every page whose type has an applier into ``state``, in order;
    a failing applier fails the fold as ``code``
    (``ANGZARR_REASON_FOLD_FAILED`` or
    ``ANGZARR_REASON_FOLD_FAILED_EMITTED``), naming the page and its cause.
    A meta-event and a type with no applier are skipped."""
    for page in pages:
        event = page_event(page)
        if event is None:
            continue
        applier = appliers.get(type_name(event.type_url))
        if applier is None:
            continue
        ctx = PageContext.of(cover, page)
        try:
            with handling(ctx):
                applier(state, event, ctx)
        except Exception as exc:  # noqa: BLE001 - the fold's cause, coded
            args = {
                reason_args.SEQUENCE: str(ctx.sequence.sequence),
                reason_args.TYPE_URL: event.type_url,
                reason_args.STATE_TYPE_URL: state_type_url(state),
            }
            raise CodedError(code, extras={**args, **as_cause(exc)}) from None


def emitted_pages(events, next_seq: int, meta: types_pb2.EventMeta) -> list:
    """``events`` (payloads a handler answered, not yet persisted), each seen
    as it will be persisted: an EventPage at the sequence it will be given
    (``next_seq`` onward, in order) with the ``meta`` its coordinator will
    stamp."""
    return [
        types_pb2.EventPage(
            event=event, meta=meta, sequence=sequence_at(next_seq + offset)
        )
        for offset, event in enumerate(events)
    ]


def call(ctx: PageContext, handler: Callable, *args):
    """Run business code that may not refuse under ``ctx``, answering what
    escapes it coded (:func:`escaped`)."""
    try:
        with handling(ctx):
            return handler(*args)
    except Exception as exc:  # noqa: BLE001 - every escape is answered, coded
        raise escaped(exc) from None


def call_command(ctx: PageContext, handler: Callable, *args):
    """Run a command handler (or one of its steps) under ``ctx``: its answer,
    or the :class:`Refused` it raised, returned, not raised; anything else
    that escapes it raised coded (:func:`escaped`)."""
    try:
        with handling(ctx):
            return handler(*args)
    except Refused as refusal:
        return refusal
    except Exception as exc:  # noqa: BLE001 - every escape is answered, coded
        raise escaped(exc) from None
