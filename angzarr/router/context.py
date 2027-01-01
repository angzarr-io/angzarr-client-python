"""What business code is handed: the context of the command or fact it
handles (:class:`CommandContext`), the place of the page it folds
(:class:`PageContext`); and the fold every component shares (decision
14.40: the starting state, then every page given, in order)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime

from google.protobuf import any_pb2
from google.protobuf.message import DecodeError, Message
from google.protobuf.timestamp_pb2 import Timestamp

from .. import _log_fields as log_fields
from .._times import EPOCH
from ..proto.io.angzarr.v1 import reason_args, types_pb2
from .calls import HandleCall, History, RecordCall, field_of, plain
from .errors import (
    ANSWER_UNWRITTEN,
    FORMAT_UNSUPPORTED,
    UNKNOWN_EDITION,
    CodedError,
    GrpcCode,
    Refused,
    any_decode_error,
    as_cause,
    escaped,
    of_kind,
    pack,
    type_name,
)
from .plain import no_list_of
from .times import recorded, to_timestamp

# An applier: (state, event Any, its PageContext).
Applier = Callable[[object, any_pb2.Any, "PageContext"], None]

# The fully-qualified names of what is left of a deleted stream, its
# tombstone, and of a stream's end (types.proto).
TOMBSTONE = types_pb2.StreamDeleted.DESCRIPTOR.full_name
ENDED = types_pb2.StreamEnded.DESCRIPTOR.full_name

# A stream's end as a handler is handed it: no event of the stream's own.
_END = pack(types_pb2.StreamEnded())

# The args of the router's own keys.
_EVENT_TYPE = "event_type"
_EDITION = "edition"

# The formats business messages are read in; none named is protobuf.
_FORMATS = ("", "protobuf")


def as_any(msg) -> any_pb2.Any:
    """``msg`` itself when it is an Any, otherwise ``msg`` packed."""
    return msg if isinstance(msg, any_pb2.Any) else pack(msg)


def _type_url(message_type) -> str:
    return "/" + message_type.DESCRIPTOR.full_name


def decode(message_type, data: bytes):
    """``data`` decoded as ``message_type``, or
    ``ANGZARR_REASON_PAYLOAD_UNDECODABLE``."""
    msg = message_type()
    try:
        msg.ParseFromString(data)
    except DecodeError as exc:
        raise any_decode_error(_type_url(message_type), exc) from None
    return msg


def sequence_at(sequence: int) -> types_pb2.Sequence:
    """The Sequence of an event at plain ``sequence``."""
    return types_pb2.Sequence(sequence=sequence)


def known_edition(*covers: types_pb2.Cover | None) -> None:
    """Refused (INVALID_ARGUMENT ``UNKNOWN_EDITION``) if any of ``covers``
    names an edition: business code would take a trial for the real thing."""
    for cover in covers:
        if cover is not None and cover.edition:
            raise CodedError(
                UNKNOWN_EDITION,
                GrpcCode.INVALID_ARGUMENT,
                {_EDITION: cover.edition},
            )


def readable(serialization: types_pb2.Serialization, type_url: str) -> None:
    """Refused (``ANGZARR_REASON_FORMAT_UNSUPPORTED``) if a business message of
    ``type_url`` comes in a format this library has no serializer for."""
    if serialization.format not in _FORMATS:
        raise CodedError(
            FORMAT_UNSUPPORTED,
            extras={
                reason_args.FORMAT: serialization.format,
                reason_args.TYPE_URL: type_url,
            },
        )


def readable_history(history: History) -> None:
    """:func:`readable` of a history's starting state and every event."""
    if history.snapshot is not None:
        snapshot = history.snapshot
        readable(snapshot.serialization, snapshot.state.type_url)
    for page in history.pages:
        readable(page.serialization, page.event.type_url)


def stream_event(page: types_pb2.EventPage) -> any_pb2.Any | None:
    """The event of a page as its aggregate reads it: its body's ``event``
    arm. A framework meta-event (the ``meta_event`` arm, decision 14.106) is
    never an aggregate's, so it has none."""
    return page.event if page.WhichOneof("body") == "event" else None


def page_event(page: types_pb2.EventPage) -> any_pb2.Any | None:
    """The event of a page as an event handler is handed it: an event of its
    stream, the stream's delete (StreamDeleted) among them, or its end, which
    the ``meta_event`` arm carries, as a packed StreamEnded."""
    if page.WhichOneof("body") == "meta_event":
        return _END if page.meta_event.WhichOneof("kind") == "ended" else None
    return stream_event(page)


def unwritten(event: any_pb2.Any) -> CodedError | None:
    """What a handler with no answer for the delete or the end of a stream
    answers ``event`` when it is one: UNIMPLEMENTED ``ANSWER_UNWRITTEN``
    naming its type, never passed over in silence. None for any other event."""
    name = type_name(event.type_url)
    if name not in (TOMBSTONE, ENDED):
        return None
    return CodedError(ANSWER_UNWRITTEN, GrpcCode.UNIMPLEMENTED, {_EVENT_TYPE: name})


def is_tombstone(page: types_pb2.EventPage) -> bool:
    """Whether ``page`` is a tombstone, what a delete leaves of a stream."""
    event = stream_event(page)
    return event is not None and type_name(event.type_url) == TOMBSTONE


@dataclass(frozen=True)
class Live:
    """What of a history counts: the part after its latest tombstone (a
    delete's). A tombstone marks that events were here once; what was
    folded before it is gone, so the stream has no prior events until one
    follows it, and a starting state older than it is gone with the rest.
    The kernel's own fold of a stream, kept so the evidence a handler is
    given agrees."""

    snapshot: types_pb2.Snapshot | None
    pages: list

    @classmethod
    def of(cls, history: History) -> Live:
        pages = list(history.pages)
        snapshot = history.snapshot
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

    - ``next_sequence``: the sequence the stream's next event takes
      (:meth:`~.calls.History.head`).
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
    - ``recorded_at``: when the input was accepted (decision 14.37), in UTC.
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
    recorded_at: datetime = EPOCH
    window: list = field(default_factory=list)

    def __post_init__(self) -> None:
        to_timestamp(self.recorded_at)

    def event_meta(
        self, program_version: str, recorded_at: Timestamp | None
    ) -> types_pb2.EventMeta:
        """The metadata every event of this decision is stamped with
        (types.proto, EventMeta), under ``program_version``: its causation, the
        input's arm with its id and its provenance, a client's without its
        Handling, which is never persisted (decisions 14.102 and 14.127);
        its correlation; and ``recorded_at``, when the input was accepted, as
        the wire has it. The coordinator
        stamps the events it keeps with it; the router folds the decision's
        own events with it, so an applier reads at decide time what replay
        hands it."""
        meta = types_pb2.EventMeta(program_version=program_version)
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
        if recorded_at is not None:
            meta.recorded_at.CopyFrom(recorded_at)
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


def _provenance(page) -> Message | None:
    arm = page.WhichOneof("provenance")
    return None if arm is None else getattr(page, arm)


def _context(arm: str, book, input_id: str, call) -> CommandContext:
    """The context of ``book``, the command or fact of ``call``, whose id is
    its page's field ``input_id``."""
    page = field_of(book, "page")
    return CommandContext(
        next_sequence=call.history.head(),
        had_prior_events=Live.of(call.history).had_events(),
        cover=field_of(book, "cover"),
        arm=arm,
        provenance=_provenance(page) if page is not None else None,
        input_id=field_of(page, input_id) if page is not None else None,
        correlation_id=field_of(page, "correlation_id") if page is not None else None,
        recorded_at=recorded(call.recorded_at),
    )


def command_context(call: HandleCall) -> CommandContext:
    """The context a command handler of ``call`` is handed, from the call
    alone, whole."""
    context = _context("command", call.command, "command_id", call)
    context.window = list(call.window)
    return context


def fact_context(call: RecordCall) -> CommandContext:
    """The context a fact handler of ``call`` is handed: as
    :func:`command_context`, with the fact's provenance and ``fact_id``, and
    no window."""
    return _context("fact", call.fact, "fact_id", call)


@dataclass(frozen=True)
class PageContext:
    """Where the event a handler folds or reacts to sits: its book's cover
    (None when it carries none), the page's sequence and its meta (None when it carries none).
    An applier sees an event's meta as its coordinator stamps it, at decide
    time (the decision's own events, folded with
    :meth:`CommandContext.event_meta`) and on replay alike."""

    cover: types_pb2.Cover | None = None
    sequence: types_pb2.Sequence = field(default_factory=types_pb2.Sequence)
    meta: types_pb2.EventMeta | None = None
    # The sequence, where there is an event that has one: what the log says.
    _known: int | None = field(default=None, repr=False, compare=False)

    @classmethod
    def of(
        cls, cover: types_pb2.Cover | None, page: types_pb2.EventPage
    ) -> PageContext:
        """The context of ``page``, a page of a book with ``cover``."""
        sequence, known = types_pb2.Sequence(), None
        if page.HasField("sequence"):
            sequence.CopyFrom(page.sequence)
            known = sequence.sequence
        return cls(cover, sequence, field_of(page, "meta"), known)

    @property
    def recorded_at(self) -> datetime:
        """When the event was recorded, in UTC."""
        meta = self.meta
        return recorded(None if meta is None else field_of(meta, "recorded_at"))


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


def state_type_url(state) -> str:
    """The type URL of a state or projection message; empty for a component
    that declares none."""
    return _type_url(state) if isinstance(state, Message) else ""


def start_state(factory: Callable[[], object], snapshot):
    """A fresh state, holding the delivered starting state when there is one
    (the snapshot the coordinator chose, decision 14.40)."""
    state = no_list_of(factory)
    declared = isinstance(state, Message)
    if declared and snapshot is not None and snapshot.HasField("state"):
        try:
            state.ParseFromString(snapshot.state.value)
        except DecodeError as exc:
            failed = any_decode_error(snapshot.state.type_url, exc)
            raise of_kind(failed, "snapshot") from None
    return state


def fold(state, pages, cover, appliers: dict[str, Applier], code: str) -> None:
    """Fold every page whose type has an applier into ``state``, in order;
    a failing applier fails the fold as ``code``
    (``ANGZARR_REASON_FOLD_FAILED`` or
    ``ANGZARR_REASON_FOLD_FAILED_EMITTED``), naming the page and its cause;
    one that crashes, as any crash (:func:`~.errors.panicked`). A meta-event
    and a type with no applier are skipped."""
    for page in pages:
        event = stream_event(page)
        if event is None:
            continue
        applier = appliers.get(type_name(event.type_url))
        if applier is None:
            continue
        ctx = PageContext.of(cover, page)
        try:
            with handling(ctx):
                no_list_of(applier, state, event, ctx)
        except Exception as exc:  # noqa: BLE001 - the fold's cause, coded
            raise fold_failed(code, state, event, ctx, exc) from None


def fold_failed(code: str, state, event, ctx, exc: BaseException) -> CodedError:
    """What ``exc``, from the fold of ``event`` into ``state``, is answered as
    (``code``, naming the page and the cause); raised as a crash when it is
    one."""
    args = {
        reason_args.SEQUENCE: str(ctx.sequence.sequence),
        reason_args.TYPE_URL: event.type_url,
        reason_args.STATE_TYPE_URL: state_type_url(state),
    }
    return CodedError(code, extras={**args, **as_cause(exc, _place(ctx))})


def _emitted_page(event, sequence: int, meta) -> types_pb2.EventPage:
    page = types_pb2.EventPage(meta=meta, sequence=sequence_at(sequence))
    if type_name(event.type_url) == ENDED:
        page.meta_event.ended.SetInParent()
    else:
        page.event.CopyFrom(event)
    return page


def emitted_pages(events, next_seq: int, meta: types_pb2.EventMeta) -> list:
    """``events`` (payloads a handler answered, not yet persisted), each seen
    as it will be persisted: an EventPage at the sequence it will be given
    (``next_seq`` onward, in order) with the ``meta`` its coordinator will
    stamp; a StreamEnded, which ends the stream, as the meta-event it is."""
    return [
        _emitted_page(event, next_seq + offset, meta)
        for offset, event in enumerate(events)
    ]


def _place(ctx: PageContext) -> dict[str, object]:
    """The stream of ``ctx``, and the sequence of its event if it has one, as a line
    of the log has them."""
    return log_fields.place(ctx.cover, ctx._known)


def call(ctx: PageContext, handler: Callable, *args):
    """Run business code that may not refuse under ``ctx``, answering what
    escapes it coded (:func:`escaped`)."""
    try:
        with handling(ctx):
            return handler(*args)
    except Exception as exc:  # noqa: BLE001 - every escape is answered, coded
        raise escaped(exc, place=_place(ctx)) from None


def written(event: any_pb2.Any, handler: Callable) -> Callable:
    """``handler``, an event handler's function for ``event``. One for the
    delete or the end of a stream whose author has not written it yet raises
    NotImplementedError: that is :func:`unwritten`, no crash."""

    def run(*args):
        try:
            return handler(*args)
        except NotImplementedError:
            missing = unwritten(event)
            if missing is None:
                raise
            raise missing from None

    return run


def call_input(kind: str, ctx: PageContext, handler: Callable, *args):
    """Run a command's or a fact's handler (or one of its steps) under
    ``ctx``: its answer, or the :class:`Refused` it raised, returned, not
    raised; anything else that escapes it raised coded (:func:`escaped`), an
    input that does not decode as one of ``kind``."""
    try:
        with handling(ctx):
            return handler(*args)
    except Refused as refusal:
        return refusal
    except Exception as exc:  # noqa: BLE001 - every escape is answered, coded
        raise escaped(exc, kind, _place(ctx)) from None
