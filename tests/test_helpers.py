"""Tests for helper functions."""

from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID as PyUUID

import pytest
from google.protobuf.any_pb2 import Any as ProtoAny

from angzarr._pb import EventPage, Sequence
from angzarr.errors import InvalidTimestampError
from angzarr.helpers import (
    CORRELATION_ID_HEADER,
    DEFAULT_EDITION,
    META_ANGZARR_DOMAIN,
    PROJECTION_DOMAIN_PREFIX,
    TYPE_URL_PREFIX,
    UNKNOWN_DOMAIN,
    decode_event,
    events_from_response,
    new_command_book,
    new_command_page,
    new_cover,
    now,
    parse_timestamp,
    proto_to_uuid,
    range_selection,
    temporal_by_sequence,
    temporal_by_time,
    type_name_from_url,
    type_url,
    type_url_matches,
    uuid_to_proto,
)


class TestConstants:
    """Tests for module constants."""

    def test_unknown_domain(self) -> None:
        assert UNKNOWN_DOMAIN == "unknown"

    def test_there_is_no_wildcard_domain(self) -> None:
        # Decision 14.53: a projector lists every domain it reads.
        import angzarr
        import angzarr.helpers
        import angzarr.router

        for module in (angzarr, angzarr.helpers, angzarr.router):
            assert not hasattr(module, "WILDCARD_DOMAIN"), module.__name__

    def test_default_edition(self) -> None:
        assert DEFAULT_EDITION == ""

    def test_meta_domain(self) -> None:
        assert META_ANGZARR_DOMAIN == "_angzarr"

    def test_projection_prefix(self) -> None:
        assert PROJECTION_DOMAIN_PREFIX == "_projection"

    def test_correlation_header(self) -> None:
        assert CORRELATION_ID_HEADER == "x-correlation-id"

    def test_type_url_prefix(self) -> None:
        assert TYPE_URL_PREFIX == "/"


# Cover/EventBook/CommandBook/Query field accessors live on the wrapper
# classes (``Cover.domain()``, ``EventBook.next_sequence()``, etc.); see
# ``test_wrappers.py``. The free-function accessors that used to live
# here were deleted along with the W-suffix wrapper aliases.


class TestUuidConversion:
    """Tests for UUID conversion functions."""

    def test_round_trip(self) -> None:
        """UUID can round-trip through proto."""
        original = PyUUID("deadbeef-dead-beef-dead-beefdeadbeef")
        proto = uuid_to_proto(original)
        result = proto_to_uuid(proto)
        assert result == original

    def test_uuid_to_proto_bytes(self) -> None:
        """uuid_to_proto sets correct bytes."""
        test_uuid = PyUUID("12345678-1234-5678-1234-567812345678")
        proto = uuid_to_proto(test_uuid)
        assert proto.value == test_uuid.bytes


# EventBook accessor free functions (next_sequence, event_pages) were
# deleted; see ``EventBook`` wrapper in ``test_wrappers.py``.


class TestEventsFromResponse:
    """Tests for events_from_response function."""

    def test_returns_none_for_none_response(self) -> None:
        """Returns empty list for None response."""
        assert events_from_response(None) == []

    def test_returns_empty_for_no_events_field(self) -> None:
        """Returns empty list when events field not set."""
        from angzarr._pb import CommandResult

        resp = CommandResult()
        assert events_from_response(resp) == []

    def test_returns_pages_when_present(self) -> None:
        """Returns event pages when present."""
        from angzarr._pb import CommandResult

        resp = CommandResult()
        resp.accepted.events.pages.add().sequence.sequence = 1
        resp.accepted.events.pages.add().sequence.sequence = 2
        result = events_from_response(resp)
        assert len(result) == 2


class TestTypeUrlHelpers:
    """Tests for type URL helper functions."""

    def test_type_url_construction(self) -> None:
        """type_url constructs full URL from a fully-qualified type name.

        Audit finding #32 (Option A): single-arg signature matching Rust."""
        result = type_url("com.example.MyMessage")
        assert result == "/com.example.MyMessage"

    def test_type_url_is_slash_plus_the_proto_full_name(self) -> None:
        """The framework protos carry their proto package (io.angzarr.v1)
        on the wire; ``type_url`` is "/" + that full name."""
        result = type_url("io.angzarr.v1.Cover")
        assert result == "/io.angzarr.v1.Cover"

    def test_wire_name_is_identity_in_python(self) -> None:
        """``wire_name`` is identity in Python — Python's protoc emits
        the full proto package on the wire, so there's no prefix to
        strip. The function exists for cross-language API symmetry
        with Rust's ``convert::wire_name``."""
        from angzarr.helpers import wire_name

        assert wire_name("examples.OrderCreated") == "examples.OrderCreated"
        assert wire_name("io.angzarr.v1.Cover") == "io.angzarr.v1.Cover"

    def test_type_name_from_url_fully_qualified(self) -> None:
        """type_name_from_url extracts fully qualified name after last slash."""
        result = type_name_from_url("type.googleapis.com/com.example.MyMessage")
        assert result == "com.example.MyMessage"

    def test_type_name_from_url_with_slash(self) -> None:
        """type_name_from_url extracts name after last slash."""
        result = type_name_from_url("prefix/MyMessage")
        assert result == "MyMessage"

    def test_type_name_from_url_plain(self) -> None:
        """type_name_from_url returns input if no separators."""
        result = type_name_from_url("MyMessage")
        assert result == "MyMessage"

    def test_type_url_matches_true(self) -> None:
        """type_url_matches returns True for exact match."""
        assert (
            type_url_matches(
                "type.googleapis.com/com.example.OrderCreated",
                "com.example.OrderCreated",
            )
            is True
        )

    def test_type_url_matches_false(self) -> None:
        """type_url_matches returns False for non-matching type name."""
        assert (
            type_url_matches(
                "type.googleapis.com/com.example.OrderCreated",
                "com.example.OrderCanceled",
            )
            is False
        )

    def test_type_url_matches_any_prefix_by_name(self) -> None:
        """Any prefix names the message after its last "/"."""
        for url in (
            "/examples.OrderCreated",
            "type.googleapis.com/examples.OrderCreated",
            "example.com/types/examples.OrderCreated",
            "examples.OrderCreated",
        ):
            assert type_url_matches(url, "examples.OrderCreated") is True

    def test_type_url_matches_distinguishes_versions(self) -> None:
        assert (
            type_url_matches("/examples.v2.OrderCreated", "examples.v1.OrderCreated")
            is False
        )

    def test_type_url_matches_post_normalize_is_exact(self) -> None:
        """Post-normalize, the comparison is exact (no suffix matching)."""
        assert (
            type_url_matches(
                "type.googleapis.com/examples.OrderCreated",
                "OrderCreated",
            )
            is False
        )


class TestTimestampHelpers:
    """Tests for timestamp helper functions."""

    def test_now_is_the_current_time_in_utc(self) -> None:
        """now returns the current time, with its zone."""
        before = datetime.now(UTC)
        ts = now()
        after = datetime.now(UTC)
        assert before <= ts <= after
        assert ts.tzinfo is UTC

    def test_parse_timestamp_valid(self) -> None:
        """parse_timestamp parses valid RFC3339."""
        ts = parse_timestamp("2024-01-15T10:30:00Z")
        assert ts == datetime(2024, 1, 15, 10, 30, tzinfo=UTC)

    def test_parse_timestamp_with_nanos(self) -> None:
        """parse_timestamp cuts what is finer than a microsecond."""
        ts = parse_timestamp("2024-01-15T10:30:00.123456789Z")
        assert ts == datetime(2024, 1, 15, 10, 30, 0, 123_456, UTC)

    def test_parse_timestamp_invalid_raises(self) -> None:
        """parse_timestamp raises InvalidTimestampError for invalid input."""
        with pytest.raises(InvalidTimestampError):
            parse_timestamp("not-a-timestamp")

    def test_parse_timestamp_error_carries_parser_message(self) -> None:
        """The parser's own text travels verbatim as ``ext_err_txt``."""
        with pytest.raises(InvalidTimestampError) as exc:
            parse_timestamp("not-a-timestamp")
        cause = exc.value.__cause__
        assert isinstance(cause, ValueError)
        assert exc.value.details == {"ext_err_txt": str(cause)}


class TestDecodeEvent:
    """Tests for decode_event function."""

    def test_returns_none_for_none_page(self) -> None:
        """Returns None for None page."""
        from angzarr._pb import Cover

        assert decode_event(None, "Cover", Cover) is None

    def test_returns_none_for_no_event_field(self) -> None:
        """Returns None when event field not set."""
        from angzarr._pb import Cover

        page = EventPage(sequence=Sequence(sequence=1))
        assert decode_event(page, "Cover", Cover) is None

    def test_returns_none_for_type_mismatch(self) -> None:
        """Returns None when type URL doesn't match."""
        from angzarr._pb import Cover

        page = EventPage(sequence=Sequence(sequence=1))
        page.event.type_url = "type.googleapis.com/some.OtherType"
        page.event.value = b""
        assert decode_event(page, "Cover", Cover) is None

    def test_returns_decoded_message(self) -> None:
        """Returns decoded message when type matches."""
        from angzarr._pb import Cover

        # Create a cover and pack it
        cover = Cover(aggregate="test", edition="abc")
        page = EventPage(sequence=Sequence(sequence=1))
        page.event.Pack(cover)

        # Use full type name for exact matching
        result = decode_event(page, "io.angzarr.v1.Cover", Cover)
        assert result is not None
        assert result.aggregate == "test"
        assert result.edition == "abc"

    def test_returns_none_when_msg_class_does_not_match_the_name(self) -> None:
        """The name matches the payload but msg_class is another type: Unpack
        refuses, and that is a mismatch: None, never an empty message."""
        from angzarr._pb import Cover, EventBook

        page = EventPage(sequence=Sequence(sequence=1))
        page.event.Pack(Cover(aggregate="test"))
        assert decode_event(page, "io.angzarr.v1.Cover", EventBook) is None

    def test_raises_decode_error_for_undecodable_payload(self) -> None:
        """A payload whose type matches but whose bytes do not decode raises
        the decoder's DecodeError: it is no mismatch, so no None."""
        from google.protobuf.message import DecodeError

        from angzarr._pb import Cover

        page = EventPage(sequence=Sequence(sequence=1))
        page.event.type_url = "type.googleapis.com/io.angzarr.v1.Cover"
        page.event.value = b"\xff\xff\xff\xff"
        with pytest.raises(DecodeError):
            decode_event(page, "io.angzarr.v1.Cover", Cover)


class TestConstructionHelpers:
    """Tests for construction helper functions."""

    def test_new_cover_minimal(self) -> None:
        """new_cover creates cover with required fields."""
        root = PyUUID("12345678-1234-5678-1234-567812345678")
        cover = new_cover("orders", root)
        assert cover.aggregate == "orders"
        assert proto_to_uuid(cover.root) == root
        assert not cover.HasField("edition")

    def test_new_cover_with_edition(self) -> None:
        """new_cover names the edition when given one."""
        root = PyUUID("12345678-1234-5678-1234-567812345678")
        cover = new_cover("orders", root, edition="branch-a")
        assert cover.edition == "branch-a"

    def test_new_command_page(self) -> None:
        """new_command_page carries the command as its payload, sent from a
        client (its provenance's client arm)."""
        any_msg = ProtoAny(type_url="test/Cmd", value=b"data")
        page = new_command_page(any_msg)
        assert page.payload == any_msg
        assert page.WhichOneof("provenance") == "client"

    def test_new_command_book(self) -> None:
        """new_command_book addresses its single page to the cover."""
        root = PyUUID("12345678-1234-5678-1234-567812345678")
        cover = new_cover("orders", root)
        any_msg = ProtoAny(type_url="test/Cmd", value=b"data")

        book = new_command_book(cover, new_command_page(any_msg))
        assert book.cover.aggregate == "orders"
        assert book.page.payload == any_msg

    def test_range_selection_lower_only(self) -> None:
        """range_selection with lower bound only."""
        r = range_selection(5)
        assert r.lower.sequence == 5
        assert r.upper.sequence == 0  # Default

    def test_range_selection_with_upper(self) -> None:
        """range_selection with both bounds."""
        r = range_selection(5, 10)
        assert r.lower.sequence == 5
        assert r.upper.sequence == 10

    def test_temporal_by_sequence(self) -> None:
        """temporal_by_sequence creates as-of query."""
        tq = temporal_by_sequence(42)
        assert tq.as_of_sequence.sequence == 42

    def test_temporal_by_time(self) -> None:
        """temporal_by_time creates time-based query."""
        ts = parse_timestamp("2024-01-15T10:30:00Z")
        tq = temporal_by_time(ts)
        assert tq.as_of_time.ToJsonString() == "2024-01-15T10:30:00Z"

    @pytest.mark.parametrize(
        "ask",
        [
            lambda: temporal_by_time(
                datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=14)))
            ),
            lambda: parse_timestamp("0001-01-01T00:00:00+14:00"),
        ],
        ids=["asked", "parsed"],
    )
    def test_a_time_outside_the_calendar_is_refused(self, ask) -> None:
        """In UTC it is of no year that a time may have."""
        with pytest.raises(InvalidTimestampError) as refused:
            ask()
        assert refused.value.code in ("TIME_OUT_OF_RANGE", "TIMESTAMP_PARSE_FAILED")

    def test_temporal_by_a_time_without_a_zone_is_refused(self) -> None:
        """Taken for UTC, the answer would be of another hour, and nothing
        would say so."""
        with pytest.raises(InvalidTimestampError) as refused:
            temporal_by_time(datetime(2024, 1, 15, 10, 30))
        assert refused.value.code == "TIME_WITHOUT_ZONE"
        assert refused.value.details == {"time": "2024-01-15T10:30:00"}


class TestAdditionalHelpers:
    """Targeted tests to fill remaining coverage gaps."""

    def test_bytes_to_uuid_text_16_bytes(self) -> None:
        from uuid import UUID as PyUUID

        from angzarr.helpers import bytes_to_uuid_text

        u = PyUUID("12345678-1234-5678-1234-567812345678")
        assert bytes_to_uuid_text(u.bytes) == str(u)

    def test_bytes_to_uuid_text_non_16_bytes(self) -> None:
        from angzarr.helpers import bytes_to_uuid_text

        assert bytes_to_uuid_text(b"\x01\x02") == "0102"

    def test_proto_uuid_to_text_none(self) -> None:
        from angzarr.helpers import proto_uuid_to_text

        assert proto_uuid_to_text(None) == ""

    def test_proto_uuid_to_text_value(self) -> None:
        from uuid import UUID as PyUUID

        from angzarr.helpers import proto_uuid_to_text, uuid_to_proto

        u = PyUUID("12345678-1234-5678-1234-567812345678")
        assert proto_uuid_to_text(uuid_to_proto(u)) == str(u)

    def test_proto_uuid_to_hex_none(self) -> None:
        from angzarr.helpers import proto_uuid_to_hex

        assert proto_uuid_to_hex(None) == ""

    def test_proto_uuid_to_hex_value(self) -> None:
        from uuid import UUID as PyUUID

        from angzarr.helpers import proto_uuid_to_hex, uuid_to_proto

        u = PyUUID("12345678-1234-5678-1234-567812345678")
        assert proto_uuid_to_hex(uuid_to_proto(u)) == u.bytes.hex()

    # ``root_id_text(cover)`` accessor moved to ``Cover.root_id_hex()``;
    # for the standard 8-4-4-4-12 text form callers can use
    # ``bytes_to_uuid_text(cover.proto().root.value)``.

    # Audit #86: edition_is_empty + edition_name_or_default deleted as
    # dead-on-arrival helpers; their tests removed in lockstep.

    def test_type_matches_none_returns_false(self) -> None:
        from angzarr._pb import Cover
        from angzarr.helpers import type_matches

        assert type_matches(None, Cover) is False

    def test_type_matches_true(self) -> None:
        from google.protobuf.any_pb2 import Any

        from angzarr._pb import Cover
        from angzarr.helpers import type_matches

        any_proto = Any()
        any_proto.Pack(Cover(aggregate="x"))
        assert type_matches(any_proto, Cover) is True

    def test_try_unpack_returns_message(self) -> None:
        from google.protobuf.any_pb2 import Any

        from angzarr._pb import Cover
        from angzarr.helpers import try_unpack

        any_proto = Any()
        any_proto.Pack(Cover(aggregate="x"))
        msg = try_unpack(any_proto, Cover)
        assert msg is not None and msg.aggregate == "x"

    def test_try_unpack_returns_none_for_mismatch(self) -> None:
        from google.protobuf.any_pb2 import Any

        from angzarr._pb import Cover, EventBook
        from angzarr.helpers import try_unpack

        any_proto = Any()
        any_proto.Pack(EventBook())
        assert try_unpack(any_proto, Cover) is None

    def test_try_unpack_raises_decode_error_for_undecodable_payload(self) -> None:
        import pytest
        from google.protobuf.any_pb2 import Any
        from google.protobuf.message import DecodeError

        from angzarr._pb import Cover
        from angzarr.helpers import full_type_url_for, try_unpack

        # The type URL names Cover, so this is no mismatch: the bytes are not
        # a protobuf encoding of anything, and the decoder's error surfaces.
        any_proto = Any(type_url=full_type_url_for(Cover), value=b"\xff\xff\xff\xff")
        with pytest.raises(DecodeError):
            try_unpack(any_proto, Cover)

    def test_unpack_raises_on_mismatch(self) -> None:
        import pytest
        from google.protobuf.any_pb2 import Any

        from angzarr._pb import Cover, EventBook
        from angzarr.helpers import unpack

        any_proto = Any()
        any_proto.Pack(EventBook())
        with pytest.raises(ValueError, match="type mismatch"):
            unpack(any_proto, Cover)

    def test_unpack_mismatch_names_expected_and_actual(self) -> None:
        from google.protobuf.any_pb2 import Any

        from angzarr._pb import Cover, EventBook
        from angzarr.helpers import unpack

        any_proto = Any()
        any_proto.Pack(EventBook())
        with pytest.raises(ValueError) as exc:
            unpack(any_proto, Cover)
        assert str(exc.value) == (
            f"type mismatch: expected {Cover.DESCRIPTOR.full_name}, "
            f"got {any_proto.type_url}"
        )

    def test_unpack_returns_message(self) -> None:
        from google.protobuf.any_pb2 import Any

        from angzarr._pb import Cover
        from angzarr.helpers import unpack

        any_proto = Any()
        any_proto.Pack(Cover(aggregate="xyz"))
        msg = unpack(any_proto, Cover)
        assert msg.aggregate == "xyz"

    def test_full_type_name(self) -> None:
        from angzarr._pb import Cover
        from angzarr.helpers import full_type_name

        assert full_type_name(Cover) == "io.angzarr.v1.Cover"

    def test_full_type_url_for_and_alias(self) -> None:
        from angzarr._pb import Cover
        from angzarr.helpers import (
            full_type_url,
            full_type_url_for,
        )

        assert full_type_url_for(Cover) == "/io.angzarr.v1.Cover"
        assert full_type_url is full_type_url_for

    def test_decode_event_propagates_an_unpack_failure(self, monkeypatch) -> None:
        import pytest

        from angzarr._pb import Cover, EventPage
        from angzarr.helpers import decode_event

        page = EventPage(sequence=Sequence(sequence=1))
        page.event.Pack(Cover(aggregate="x"))

        def boom(self, _msg):
            raise RuntimeError("decoding failed")

        # Whatever Unpack raises reaches the caller: nothing is swallowed.
        monkeypatch.setattr(type(page.event), "Unpack", boom)
        with pytest.raises(RuntimeError, match="decoding failed"):
            decode_event(page, "io.angzarr.v1.Cover", Cover)


# Audit #86 reverted 2026-04-29: edition propagation moved to
# coordinator-contract; the four `TestPropagateEditionFrom` tests
# were deleted along with the `propagate_edition_from` helper.


class TestCorrelatedMetadata:
    """Audit #69: ``correlated_metadata`` mirrors Rust's
    ``proto_ext::correlated_request`` — same wire surface
    (``x-correlation-id`` header), per-language idiomatic call shape."""

    def test_returns_metadata_pair_for_non_empty_id(self) -> None:
        from angzarr.helpers import (
            CORRELATION_ID_HEADER,
            correlated_metadata,
        )

        md = correlated_metadata("abc-123")
        assert md == [(CORRELATION_ID_HEADER, "abc-123")]

    def test_returns_empty_list_for_empty_id(self) -> None:
        from angzarr.helpers import correlated_metadata

        assert correlated_metadata("") == []

    def test_uuid_format_id_passes_through(self) -> None:
        from angzarr.helpers import (
            CORRELATION_ID_HEADER,
            correlated_metadata,
        )

        uuid_id = "550e8400-e29b-41d4-a716-446655440000"
        md = correlated_metadata(uuid_id)
        assert md == [(CORRELATION_ID_HEADER, uuid_id)]

    def test_header_value_is_x_correlation_id(self) -> None:
        # Cross-language wire contract — Rust and every grpc-py caller
        # must agree on this exact header name.
        from angzarr.helpers import CORRELATION_ID_HEADER

        assert CORRELATION_ID_HEADER == "x-correlation-id"

    def test_alphanumeric_dash_underscore_id_passes(self) -> None:
        # Mirrors Rust's `test_correlated_request_with_common_id_formats`.
        from angzarr.helpers import (
            CORRELATION_ID_HEADER,
            correlated_metadata,
        )

        for sample in ["abc123", "req-42", "trace_001", "corr.7"]:
            md = correlated_metadata(sample)
            assert md == [(CORRELATION_ID_HEADER, sample)], sample

    def test_returns_list_not_tuple(self) -> None:
        # grpc-py expects metadata as a list/iterable of 2-tuples; pin
        # the outer container shape to avoid silently passing the wrong
        # type to a stub call.
        from angzarr.helpers import correlated_metadata

        assert isinstance(correlated_metadata("x"), list)
        assert isinstance(correlated_metadata("x")[0], tuple)
        assert len(correlated_metadata("x")[0]) == 2

    def test_proto_uuid_renders_its_text_form(self) -> None:
        # Correlation travels as a proto UUID (CommandPage.correlation_id); the header carries its standard text form.
        from angzarr.helpers import correlated_metadata

        u = PyUUID("0192f0c1-0000-7000-8000-00000000c0de")
        assert correlated_metadata(uuid_to_proto(u)) == [
            (CORRELATION_ID_HEADER, str(u))
        ]

    def test_unset_proto_uuid_skips_the_header(self) -> None:
        from angzarr._pb import UUID
        from angzarr.helpers import correlated_metadata

        assert correlated_metadata(UUID()) == []
        assert correlated_metadata(None) == []
