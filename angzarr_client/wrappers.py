"""User-facing wrappers around Angzarr framework proto types.

Each wrapper takes the underlying proto in its constructor and exposes
domain accessors as methods. The raw proto is reachable via the
:meth:`Wrapped.proto` interface method (``wrapper.proto()``) when
callers need direct field access.

Cover-bearing wrappers (:class:`Cover`, :class:`EventBook`,
:class:`CommandBook`, :class:`Query`) inherit shared accessors from
:class:`CoverBearer`. Page wrappers (:class:`EventPage`,
:class:`CommandPage`) and :class:`CommandResult` are not Cover-bearers
and define their own surface.

Naming: wrapper class names shadow the proto type names. Internal code
that wants the raw proto imports it from
``angzarr_client.proto.angzarr`` directly; user code reaches for the
wrapper from ``angzarr_client``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TypeVar
from uuid import UUID as PyUUID

from ._pb import (
    CommandBook as _CommandBookProto,
)
from ._pb import (
    CommandPage as _CommandPageProto,
)
from ._pb import (
    CommandResult as _CommandResultProto,
)
from ._pb import (
    Cover as _CoverProto,
)
from ._pb import (
    EventBook as _EventBookProto,
)
from ._pb import (
    EventPage as _EventPageProto,
)
from ._pb import (
    Query as _QueryProto,
)
from .helpers import type_url_matches

T = TypeVar("T")

# Canonical domain identifiers — user code reaches for these via
# ``from angzarr_client import UNKNOWN_DOMAIN`` etc.
UNKNOWN_DOMAIN = "unknown"


class Wrapped(ABC):
    """Interface every angzarr wrapper implements.

    Wrappers expose two surfaces:

    1. Method-style accessors for common needs (e.g. :meth:`Cover.domain`).
    2. The raw proto for everything else, via :meth:`proto`.

    Cross-language note: ``proto()`` is the documented escape hatch for
    callers that want direct proto field access (e.g. for serialization,
    for fields that don't have a wrapper accessor, for proto-specific
    methods like ``HasField``). Other languages will provide an
    equivalent method (e.g. Java ``Cover.proto()``).
    """

    @abstractmethod
    def proto(self):
        """Return the wrapped proto message."""


class CoverBearer(Wrapped):
    """Shared accessors for proto types that carry a ``Cover`` field.

    Subclasses set ``self._proto`` and override :meth:`_cover_proto` to
    return the embedded Cover (or ``None`` if missing). The default
    implementation assumes ``self._proto`` is itself a Cover — only
    :class:`Cover` relies on the default; the others override.
    """

    def _cover_proto(self) -> _CoverProto | None:
        # Default: the wrapped proto IS a Cover (used by Cover wrapper).
        return self.proto()  # type: ignore[return-value]

    def domain(self) -> str:
        """Get the cover's aggregate, falling back to
        :data:`UNKNOWN_DOMAIN`."""
        c = self._cover_proto()
        if c is None or not c.aggregate:
            return UNKNOWN_DOMAIN
        return c.aggregate

    def root_uuid(self) -> PyUUID | None:
        """Extract the root UUID, or None if missing/malformed."""
        c = self._cover_proto()
        if c is None or not c.HasField("root"):
            return None
        try:
            return PyUUID(bytes=c.root.value)
        except ValueError:
            return None

    def root_id_hex(self) -> str:
        """Root UUID as hex, or empty string if missing."""
        c = self._cover_proto()
        if c is None or not c.HasField("root"):
            return ""
        return c.root.value.hex()

    def edition(self) -> str | None:
        """Edition name, or None when missing/empty."""
        c = self._cover_proto()
        if c is None or not c.HasField("edition") or not c.edition:
            return None
        return c.edition

    def routing_key(self) -> str:
        """Bus routing key (currently the domain)."""
        return self.domain()

    def cache_key(self) -> str:
        """Cache key derived from edition + domain + root."""
        return f"{self.edition() or ''}:{self.domain()}:{self.root_id_hex()}"


class Cover(CoverBearer):
    """Wrapper for the ``Cover`` proto."""

    def __init__(self, proto: _CoverProto) -> None:
        self._proto = proto

    def proto(self) -> _CoverProto:
        return self._proto


class EventBook(CoverBearer):
    """Wrapper for the ``EventBook`` proto."""

    def __init__(self, proto: _EventBookProto) -> None:
        self._proto = proto

    def proto(self) -> _EventBookProto:
        return self._proto

    def _cover_proto(self) -> _CoverProto | None:
        return self._proto.cover if self._proto.HasField("cover") else None

    def cover(self) -> Cover:
        """The wrapped cover.

        Always returns a :class:`Cover` — when the underlying proto
        has no cover field set, the wrapper is built around the
        proto's default-instance cover, so accessors like
        ``.domain()`` still work (returning the canonical empty
        responses, e.g. :data:`UNKNOWN_DOMAIN`).
        """
        return Cover(self._proto.cover)

    def next_sequence(self) -> int:
        """The sequence the stream's next event takes: one past the book's
        last event, 0 for a book with none."""
        pages = self._proto.pages
        return pages[-1].sequence.sequence + 1 if pages else 0

    def is_empty(self) -> bool:
        """True if there are no event pages."""
        return len(self._proto.pages) == 0

    def pages(self) -> list[EventPage]:
        """All event pages, wrapped."""
        return [EventPage(p) for p in self._proto.pages]

    def first_page(self) -> EventPage | None:
        """First event page, or None when empty."""
        if not self._proto.pages:
            return None
        return EventPage(self._proto.pages[0])

    def last_page(self) -> EventPage | None:
        """Last event page, or None when empty."""
        if not self._proto.pages:
            return None
        return EventPage(self._proto.pages[-1])


class CommandBook(CoverBearer):
    """Wrapper for the ``CommandBook`` proto."""

    def __init__(self, proto: _CommandBookProto) -> None:
        self._proto = proto

    def proto(self) -> _CommandBookProto:
        return self._proto

    def _cover_proto(self) -> _CoverProto | None:
        return self._proto.cover if self._proto.HasField("cover") else None

    def cover(self) -> Cover:
        """The wrapped cover (always present; default-instance if not set).

        See :meth:`EventBook.cover` for the rationale.
        """
        return Cover(self._proto.cover)

    def first_command(self) -> CommandPage | None:
        """The book's command page, or None when it has none."""
        if not self._proto.HasField("page"):
            return None
        return CommandPage(self._proto.page)


class Query(CoverBearer):
    """Wrapper for the ``Query`` proto."""

    def __init__(self, proto: _QueryProto) -> None:
        self._proto = proto

    def proto(self) -> _QueryProto:
        return self._proto

    def _cover_proto(self) -> _CoverProto | None:
        return self._proto.cover if self._proto.HasField("cover") else None

    def cover(self) -> Cover:
        """The wrapped cover (always present; default-instance if not set).

        See :meth:`EventBook.cover` for the rationale.
        """
        return Cover(self._proto.cover)


class EventPage(Wrapped):
    """Wrapper for the ``EventPage`` proto."""

    def __init__(self, proto: _EventPageProto) -> None:
        self._proto = proto

    def proto(self) -> _EventPageProto:
        return self._proto

    def sequence_num(self) -> int:
        """The page's plain sequence in its stream (0 when unset)."""
        return self._proto.sequence.sequence

    def _event(self):
        """The page's event (its body's event arm), or None for a
        meta-event or no body."""
        if self._proto.WhichOneof("body") != "event":
            return None
        return self._proto.event

    def type_url(self) -> str | None:
        """Event payload's type URL, or None if missing."""
        event = self._event()
        return None if event is None else event.type_url

    def payload(self) -> bytes | None:
        """Raw event payload bytes, or None if missing."""
        event = self._event()
        return None if event is None else event.value

    def decode_typed(self, msg_class: type[T]) -> T | None:
        """Decode the event payload into ``msg_class`` when the type URL names
        it (the full name after the last ``/``, any prefix).

        Returns None when there is no event payload or it names another type
        (including ``Any.Unpack`` refusing ``msg_class``): a mismatch, never an
        empty message. A payload whose type matches but whose bytes do not
        decode is an error, not a mismatch: the decoder's
        ``google.protobuf.message.DecodeError`` is raised, as ``decode_event``,
        ``try_unpack`` and ``unpack`` raise it. Nothing else is caught.
        """
        event = self._event()
        if event is None:
            return None
        if not type_url_matches(event.type_url, msg_class.DESCRIPTOR.full_name):
            return None
        msg = msg_class()
        if not event.Unpack(msg):
            return None
        return msg


class CommandPage(Wrapped):
    """Wrapper for the ``CommandPage`` proto."""

    def __init__(self, proto: _CommandPageProto) -> None:
        self._proto = proto

    def proto(self) -> _CommandPageProto:
        return self._proto

    def _payload(self):
        """The command's payload, or None."""
        return self._proto.payload if self._proto.HasField("payload") else None

    def type_url(self) -> str | None:
        """The command payload's type URL, or None if missing."""
        payload = self._payload()
        return None if payload is None else payload.type_url

    def payload(self) -> bytes | None:
        """The command's raw payload bytes, or None if missing."""
        payload = self._payload()
        return None if payload is None else payload.value


class CommandResult(Wrapped):
    """Wrapper for the ``CommandResult`` proto: a command's decision,
    accepted (its events) or refused (its typed refusal), both business
    answers (decision 14.124)."""

    def __init__(self, proto: _CommandResultProto) -> None:
        self._proto = proto

    def proto(self) -> _CommandResultProto:
        return self._proto

    def is_refused(self) -> bool:
        """Whether the command was refused."""
        return self._proto.WhichOneof("answer") == "refused"

    def refusal(self):
        """The typed refusal (an Any), or None when accepted."""
        return self._proto.refused if self.is_refused() else None

    def events_book(self) -> EventBook | None:
        """The wrapped accepted EventBook, or None when refused or unset."""
        if self._proto.WhichOneof("answer") != "accepted":
            return None
        return EventBook(self._proto.accepted.events)

    def events(self) -> list[EventPage]:
        """All accepted event pages, wrapped; none when refused."""
        book = self.events_book()
        return [] if book is None else book.pages()
