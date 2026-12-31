"""Pure utility helpers for working with Angzarr proto types.

Cover/book/page accessors live on the wrapper classes in
``angzarr.wrappers`` (e.g. ``Cover.domain()``,
``EventBook.next_sequence()``). What stays here are functions that
either don't take a wrapped proto, take a primitive, or build a new
proto from scratch.
"""

from datetime import UTC, datetime
from typing import TypeVar
from uuid import UUID as PyUUID

from google.protobuf.any_pb2 import Any as ProtoAny
from google.protobuf.message import Message
from google.protobuf.timestamp_pb2 import Timestamp

from . import _times
from ._pb import (
    UUID,
    CommandBook,
    CommandPage,
    Cover,
    EventPage,
    Sequence,
    SequenceRange,
    TemporalQuery,
)
from .errors import InvalidTimestampError

# Type variable for generic message type
T = TypeVar("T", bound=Message)

# Constants matching Rust proto_ext::constants
UNKNOWN_DOMAIN = "unknown"
DEFAULT_EDITION = ""
META_ANGZARR_DOMAIN = "_angzarr"
PROJECTION_DOMAIN_PREFIX = "_projection"
PROJECTION_TYPE_URL = "io.angzarr.v1.Projection"
CORRELATION_ID_HEADER = "x-correlation-id"
# Emitted Any type URLs are "/" + the fully-qualified message name; any
# prefix is accepted on input, the name being the text after the last "/".
TYPE_URL_PREFIX = "/"


# UUID conversion


def uuid_to_proto(u: PyUUID) -> UUID:
    """Convert a Python UUID to a proto UUID."""
    return UUID(value=u.bytes)


def proto_to_uuid(u: UUID) -> PyUUID:
    """Convert a proto UUID to Python UUID."""
    return PyUUID(bytes=u.value)


def proto_uuid_to_hex(u: UUID | None) -> str:
    """Convert a proto UUID to hex string format."""
    if u is None:
        return ""
    return u.value.hex()


def bytes_to_uuid_text(b: bytes) -> str:
    """Convert raw bytes to a standard UUID text format.

    16-byte input formats as the canonical 8-4-4-4-12 UUID; other lengths
    fall back to hex.
    """
    if len(b) == 16:
        return str(PyUUID(bytes=b))
    return b.hex()


def proto_uuid_to_text(u: UUID | None) -> str:
    """Convert a proto UUID to its standard text format."""
    if u is None:
        return ""
    return bytes_to_uuid_text(u.value)


# EventBook / response extraction utilities (string- or class-keyed —
# wrappers handle the typed-message-class shortcut).


def events_from_response(resp) -> list[EventPage]:
    """Extract the event pages list from a ``CommandResult`` (or a
    ``CommandSyncResult``): its accepted events.

    Returns ``[]`` for a refused command or a missing/empty events book.
    The wrapper-method equivalent is ``CommandResponse(resp).events()``
    (which returns a list of wrapped pages); this free function returns raw
    protos for the common case where the caller just wants to iterate them.
    """
    if resp is None or resp.WhichOneof("answer") != "accepted":
        return []
    return list(resp.accepted.events.pages)


def decode_event(page: EventPage, full_type_name: str, msg_class: type[T]) -> T | None:
    """Decode a page's event payload if its type URL matches the given name.

    Runtime-name dispatch — ``full_type_name`` is the fully-qualified
    proto name (e.g. ``"my.pkg.v1.SomethingHappened"``), compared exactly with the
    name after the type URL's last ``/`` (any prefix). The class-keyed shortcut is
    ``EventPage(page).decode_typed(msg_class)`` (derives the name from
    ``msg_class.DESCRIPTOR.full_name``); use this free function when the
    type name is a runtime variable.

    Returns None when there is no page or payload, or the type does not
    match: the type URL names another type, or ``msg_class`` is not the type
    the name and payload agree on (``Any.Unpack`` refuses it). A mismatch is
    never an empty message. A payload whose type matches but whose bytes do
    not decode is an error, not a mismatch: the decoder's
    ``google.protobuf.message.DecodeError`` is raised, as ``try_unpack``,
    ``unpack`` and ``EventPage.decode_typed`` raise it.
    """
    if page is None or page.WhichOneof("body") != "event":
        return None
    if not type_url_matches(page.event.type_url, full_type_name):
        return None
    msg = msg_class()
    if not page.event.Unpack(msg):
        return None
    return msg


# Type URL helpers


def wire_name(full_name: str) -> str:
    """Cross-language alias — identity in Python.

    Audit finding #32. Python's protoc emits ``DESCRIPTOR.full_name`` and
    ``Pack()`` type URLs with the full ``angzarr.proto.*`` package
    prefix already, so no stripping is needed. The shim exists so
    cross-language code can call ``wire_name`` in either language.
    """
    return full_name


def type_url(type_name: str) -> str:
    """Construct a full type URL from a fully-qualified message type name."""
    return f"{TYPE_URL_PREFIX}{wire_name(type_name)}"


def type_name_from_url(type_url_str: str) -> str:
    """Extract the wire-format type name from a type URL.

    Returns the part after the last ``/``. Inputs with no slash are
    returned unchanged.
    """
    if "/" in type_url_str:
        return type_url_str.rsplit("/", 1)[1]
    return type_url_str


def type_url_matches(type_url_str: str, type_name: str) -> bool:
    """Whether a type URL names ``type_name``: the text after its last ``/``
    (whatever the prefix) equals the fully-qualified name exactly."""
    return type_name_from_url(type_url_str) == wire_name(type_name)


# Alias for Rust API consistency
type_url_matches_exact = type_url_matches


# Type-safe reflection helpers


def type_matches(any_proto: ProtoAny, msg_class: type[T]) -> bool:
    """Check if an Any contains a message of the given type using DESCRIPTOR."""
    if any_proto is None:
        return False
    return any_proto.Is(msg_class.DESCRIPTOR)


def try_unpack(any_proto: ProtoAny, msg_class: type[T]) -> T | None:
    """Unpack an Any to msg_class if its type matches, returning None when it
    does not (or there is no Any).

    A payload whose type matches but whose bytes do not decode is an error,
    not a mismatch: the decoder's ``google.protobuf.message.DecodeError``
    is raised, as ``unpack`` raises it.
    """
    if not type_matches(any_proto, msg_class):
        return None
    msg = msg_class()
    any_proto.Unpack(msg)
    return msg


def unpack(any_proto: ProtoAny, msg_class: type[T]) -> T:
    """Unpack an Any to msg_class, raising ValueError if type doesn't match."""
    if not type_matches(any_proto, msg_class):
        expected = full_type_name(msg_class)
        raise ValueError(
            f"type mismatch: expected {expected}, got {any_proto.type_url}"
        )
    msg = msg_class()
    any_proto.Unpack(msg)
    return msg


def full_type_name(msg_class: type[Message]) -> str:
    """Get the fully-qualified type name from a message class DESCRIPTOR."""
    return msg_class.DESCRIPTOR.full_name


def full_type_url_for(msg_class: type[Message]) -> str:
    """Get the full type URL for a message class."""
    return TYPE_URL_PREFIX + full_type_name(msg_class)


# Alias for Rust API consistency
full_type_url = full_type_url_for


# Timestamp helpers


def now() -> datetime:
    """The current time, in UTC."""
    return datetime.now(UTC)


def parse_timestamp(rfc3339: str) -> datetime:
    """The time that an RFC 3339 text names, in UTC. What is finer than a
    microsecond is cut off."""
    try:
        ts = Timestamp()
        ts.FromJsonString(rfc3339)
        return _times.moment(ts)
    except _times.BadTime as bad:
        raise InvalidTimestampError(bad.code, details=bad.details) from None
    except ValueError as e:
        # protobuf's own text, a third party's, travels verbatim
        # (decision 14.37).
        raise InvalidTimestampError(details={"ext_err_txt": str(e)}) from e


# Construction helpers (build proto messages from primitives)


def new_cover(domain_name: str, root: PyUUID, edition: str | None = None) -> Cover:
    """Create a Cover for the stream (aggregate, edition, root); ``edition``
    None is the main timeline."""
    cover = Cover(aggregate=domain_name, root=uuid_to_proto(root))
    if edition is not None:
        cover.edition = edition
    return cover


def new_command_page(command: ProtoAny) -> CommandPage:
    """Create a client's command page carrying ``command``."""
    page = CommandPage(payload=command)
    page.client.SetInParent()
    return page


def new_command_book(cover: Cover, page: CommandPage) -> CommandBook:
    """Create a CommandBook addressing ``cover`` with its single ``page``."""
    book = CommandBook()
    book.cover.CopyFrom(cover)
    book.page.CopyFrom(page)
    return book


def range_selection(lower: int, upper: int | None = None) -> SequenceRange:
    """Create a sequence range selection."""
    r = SequenceRange(lower=Sequence(sequence=lower))
    if upper is not None:
        r.upper.CopyFrom(Sequence(sequence=upper))
    return r


def temporal_by_sequence(seq: int) -> TemporalQuery:
    """Create a temporal selection as-of a sequence."""
    return TemporalQuery(as_of_sequence=Sequence(sequence=seq))


def temporal_by_time(moment: datetime) -> TemporalQuery:
    """Create a temporal selection as of ``moment``. One without a zone is
    refused: :class:`~angzarr.errors.InvalidTimestampError`,
    ``TIME_WITHOUT_ZONE``; one outside the calendar in UTC too,
    ``TIME_OUT_OF_RANGE``."""
    try:
        return TemporalQuery(as_of_time=_times.timestamp(moment))
    except _times.BadTime as bad:
        raise InvalidTimestampError(bad.code, details=bad.details) from None


def correlated_metadata(correlation_id: str | UUID | None) -> list[tuple[str, str]]:
    """Build gRPC metadata carrying the ``x-correlation-id`` header.

    ``correlation_id`` is the header text, or a proto UUID rendered in its
    standard text form. Returns the list shape grpcio expects on stub
    calls. An empty or unset correlation ID produces an empty list — the
    header is skipped, never sent as a blank value. Audit #69.
    """
    if isinstance(correlation_id, UUID):
        correlation_id = proto_uuid_to_text(correlation_id)
    if not correlation_id:
        return []
    return [(CORRELATION_ID_HEADER, correlation_id)]
