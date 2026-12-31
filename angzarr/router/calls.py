"""What one stream of the component contract hands business logic, whole
(angzarr-project docs/design/handler-contract.md section 9).

A command or a fact comes in parts, one event in a message, the input last,
once: that part says that the history before it is complete, so a stream that
ends without it is discarded. :class:`HandleCall` and :class:`RecordCall` are
those parts gathered. A policy and a projector are sent the events of one
delivery in one stream, its cover first and once, each event answered before
the next is sent: a :class:`Delivery` gives one :class:`EventCall` for each.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from google.protobuf.timestamp_pb2 import Timestamp

from ..proto.io.angzarr.v1 import types_pb2
from .errors import CALL_NOT_WHOLE, CodedError, GrpcCode


def field_of(msg, name: str):
    """``msg``'s message field ``name``, or None when it is unset."""
    return getattr(msg, name) if msg.HasField(name) else None


def plain(sequence: types_pb2.Sequence | None) -> int:
    """The plain sequence of ``sequence``, 0 when unset."""
    return 0 if sequence is None else sequence.sequence


def not_whole() -> CodedError:
    """INVALID_ARGUMENT ``CALL_NOT_WHOLE``: a stream whose parts are missing or
    out of their place."""
    return CodedError(CALL_NOT_WHOLE, GrpcCode.INVALID_ARGUMENT)


@dataclass
class History:
    """What an aggregate's logic is given of its stream: the state it starts
    from, if one is offered, and every event after that, in order."""

    cover: types_pb2.Cover | None = None
    snapshot: types_pb2.Snapshot | None = None
    pages: list = field(default_factory=list)

    def head(self) -> int:
        """The sequence the stream's next event takes: one past its last
        event, past its snapshot where no event follows, else 0."""
        if self.pages:
            return plain(self.pages[-1].sequence) + 1
        return 0 if self.snapshot is None else plain(self.snapshot.sequence) + 1

    def _start(self, snapshot: types_pb2.Snapshot) -> None:
        if self.snapshot is not None or self.pages:
            raise not_whole()
        self.snapshot = snapshot

    def _follow(self, page: types_pb2.EventPage) -> None:
        if plain(page.sequence) < self.head():
            raise not_whole()
        self.pages.append(page)


@dataclass
class HandleCall:
    """One stream of ``CommandHandlerService.Handle``: a command, the stream it
    addresses, and an AGGREGATE_HANDLES command's window."""

    command: types_pb2.CommandBook
    history: History = field(default_factory=History)
    window: list = field(default_factory=list)
    recorded_at: Timestamp | None = None

    @classmethod
    def gathered(cls, parts: Iterable) -> HandleCall:
        """The call that ``parts`` (HandleRequest messages) make; one whose
        parts are missing or out of place is ``CALL_NOT_WHOLE``."""
        history, window = History(), History()
        parts = iter(parts)
        for request in parts:
            part = request.WhichOneof("part")
            if part == "window":
                window._follow(request.window)
            elif part == "command" and _last(parts):
                book = _book(request.command, "command")
                history.cover = field_of(book, "cover")
                at = field_of(request.command, "recorded_at")
                return cls(book, history, window.pages, at)
            else:
                _gather(history, request, part, allowed=not window.pages)
        raise not_whole()


@dataclass
class RecordCall:
    """One stream of ``CommandHandlerService.Record``: a fact and the stream it
    addresses."""

    fact: types_pb2.ReferenceBook
    history: History = field(default_factory=History)
    recorded_at: Timestamp | None = None

    @classmethod
    def gathered(cls, parts: Iterable) -> RecordCall:
        """The call that ``parts`` (RecordRequest messages) make, as
        :meth:`HandleCall.gathered`."""
        history = History()
        parts = iter(parts)
        for request in parts:
            part = request.WhichOneof("part")
            if part == "fact" and _last(parts):
                book = _book(request.fact, "fact")
                history.cover = field_of(book, "cover")
                return cls(book, history, field_of(request.fact, "recorded_at"))
            _gather(history, request, part, allowed=True)
        raise not_whole()


def _book(part, name: str):
    """The book ``name`` of the call's last part, which is nothing without."""
    book = field_of(part, name)
    if book is None:
        raise not_whole()
    return book


def _last(parts: Iterator) -> bool:
    return next(parts, None) is None


def _gather(history: History, request, part: str | None, *, allowed: bool) -> None:
    """``request``'s part of ``history``, where one is ``allowed``."""
    if allowed and part == "snapshot":
        history._start(request.snapshot)
    elif allowed and part == "event":
        history._follow(request.event)
    else:
        raise not_whole()


@dataclass(frozen=True)
class EventCall:
    """One event for a policy or a projector: its stream's cover and its
    page."""

    cover: types_pb2.Cover
    event: types_pb2.EventPage


def one_message(parts: Iterable):
    """The one message of a stream that hands over one thing whole: a refusal, or
    anything of a reactor's."""
    parts = iter(parts)
    message = next(parts, None)
    if message is None or not _last(parts):
        raise not_whole()
    return message


class Delivery:
    """The parts of one stream of ``PolicyService.React`` or
    ``ProjectorService.Project`` as they come: the cover, first and once, then
    each event, taken one at a time, since the next is sent only once this one
    is answered."""

    def __init__(self) -> None:
        self._cover: types_pb2.Cover | None = None

    def take(self, request) -> EventCall | None:
        """The event ``request`` (a ReactRequest or a ProjectRequest) hands
        over, to be answered; None for the cover. Any other part, or one out
        of place, is ``CALL_NOT_WHOLE``."""
        part = request.WhichOneof("part")
        if part == "cover" and self._cover is None:
            self._cover = request.cover
            return None
        if part == "event" and self._cover is not None:
            return EventCall(self._cover, request.event)
        raise not_whole()
