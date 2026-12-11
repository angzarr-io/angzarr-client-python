"""Tests for protobuf wrapper classes."""

from uuid import UUID as PyUUID

import pytest
from google.protobuf.message import DecodeError

from angzarr_client._pb import (
    CommandBook as CommandBookProto,
)
from angzarr_client._pb import (
    CommandPage as CommandPageProto,
)
from angzarr_client._pb import (
    CommandResult as CommandResponseProto,
)
from angzarr_client._pb import (
    Cover as CoverProto,
)
from angzarr_client._pb import (
    EventBook as EventBookProto,
)
from angzarr_client._pb import (
    EventPage as EventPageProto,
)
from angzarr_client._pb import (
    Query as QueryProto,
)
from angzarr_client._pb import (
    Sequence as SequenceProto,
)
from angzarr_client.helpers import (
    UNKNOWN_DOMAIN,
    uuid_to_proto,
)
from angzarr_client.wrappers import (
    CommandBook,
    CommandPage,
    CommandResult,
    Cover,
    EventBook,
    EventPage,
    Query,
)


class TestEventBookW:
    """Tests for EventBook wrapper class."""

    def test_constructor_accepts_proto(self) -> None:
        """Wrapper accepts EventBook proto in constructor."""
        proto = EventBookProto()
        wrapper = EventBook(proto)
        assert wrapper.proto() is proto

    def test_next_sequence_returns_value(self) -> None:
        """next_sequence returns the next_sequence field."""
        proto = EventBookProto()
        proto.next_sequence.sequence = 5
        wrapper = EventBook(proto)
        assert wrapper.next_sequence() == 5

    def test_next_sequence_default_zero(self) -> None:
        """next_sequence returns 0 for new EventBook."""
        wrapper = EventBook(EventBookProto())
        assert wrapper.next_sequence() == 0

    def test_pages_returns_wrapped_list(self) -> None:
        """pages returns event pages as wrapped EventPage instances."""
        proto = EventBookProto()
        page1 = EventPageProto(sequence=SequenceProto(sequence=1))
        page2 = EventPageProto(sequence=SequenceProto(sequence=2))
        proto.pages.extend([page1, page2])
        wrapper = EventBook(proto)
        result = wrapper.pages()
        assert len(result) == 2
        assert isinstance(result[0], EventPage)
        assert isinstance(result[1], EventPage)
        assert result[0].proto().sequence.sequence == 1
        assert result[1].proto().sequence.sequence == 2

    def test_pages_returns_empty_list_when_none(self) -> None:
        """pages returns empty list for new EventBook."""
        wrapper = EventBook(EventBookProto())
        assert wrapper.pages() == []

    def test_domain_returns_domain_from_cover(self) -> None:
        """domain returns domain from embedded cover."""
        proto = EventBookProto()
        proto.cover.aggregate = "orders"
        wrapper = EventBook(proto)
        assert wrapper.domain() == "orders"

    def test_domain_returns_unknown_when_not_set(self) -> None:
        """domain returns UNKNOWN_DOMAIN when cover not set."""
        wrapper = EventBook(EventBookProto())
        assert wrapper.domain() == UNKNOWN_DOMAIN

    def test_root_uuid_returns_uuid(self) -> None:
        """root_uuid returns Python UUID from cover."""
        test_uuid = PyUUID("12345678-1234-5678-1234-567812345678")
        proto = EventBookProto()
        proto.cover.root.CopyFrom(uuid_to_proto(test_uuid))
        wrapper = EventBook(proto)
        assert wrapper.root_uuid() == test_uuid

    def test_root_uuid_returns_none_when_not_set(self) -> None:
        """root_uuid returns None when root not set."""
        wrapper = EventBook(EventBookProto())
        assert wrapper.root_uuid() is None

    def test_edition_returns_edition_name(self) -> None:
        """edition returns edition name from cover."""
        proto = EventBookProto()
        proto.cover.edition = "v2"
        wrapper = EventBook(proto)
        assert wrapper.edition() == "v2"

    def test_edition_returns_none_when_not_set(self) -> None:
        """edition returns None when not set."""
        wrapper = EventBook(EventBookProto())
        assert wrapper.edition() is None

    def test_routing_key_returns_domain(self) -> None:
        """routing_key returns the domain."""
        proto = EventBookProto()
        proto.cover.aggregate = "inventory"
        wrapper = EventBook(proto)
        assert wrapper.routing_key() == "inventory"

    def test_cache_key_returns_domain_and_root(self) -> None:
        """cache_key returns domain:root_hex format when no edition."""
        test_uuid = PyUUID("12345678-1234-5678-1234-567812345678")
        proto = EventBookProto()
        proto.cover.aggregate = "orders"
        proto.cover.root.CopyFrom(uuid_to_proto(test_uuid))
        wrapper = EventBook(proto)
        assert wrapper.cache_key() == f":orders:{test_uuid.bytes.hex()}"

    def test_cover_wrapper_returns_cover_w(self) -> None:
        """cover_wrapper returns a Cover wrapping the cover."""
        proto = EventBookProto()
        proto.cover.aggregate = "test"
        wrapper = EventBook(proto)
        cover_w = wrapper.cover()
        assert isinstance(cover_w, Cover)
        assert cover_w.domain() == "test"


class TestCommandBookW:
    """Tests for CommandBook wrapper class."""

    def test_constructor_accepts_proto(self) -> None:
        """Wrapper accepts CommandBook proto in constructor."""
        proto = CommandBookProto()
        wrapper = CommandBook(proto)
        assert wrapper.proto() is proto

    def test_first_command_wraps_the_single_page(self) -> None:
        """first_command wraps the book's one command page."""
        proto = CommandBookProto()
        proto.page.payload.Pack(CoverProto(aggregate="x"))
        first = CommandBook(proto).first_command()
        assert isinstance(first, CommandPage)
        assert first.proto() == proto.page

    def test_domain_returns_domain_from_cover(self) -> None:
        """domain returns domain from embedded cover."""
        proto = CommandBookProto()
        proto.cover.aggregate = "fulfillment"
        wrapper = CommandBook(proto)
        assert wrapper.domain() == "fulfillment"


class TestCoverW:
    """Tests for Cover wrapper class."""

    def test_constructor_accepts_proto(self) -> None:
        """Wrapper accepts Cover proto in constructor."""
        proto = CoverProto(aggregate="test")
        wrapper = Cover(proto)
        assert wrapper.proto() is proto

    def test_domain_returns_domain(self) -> None:
        """domain returns the domain field."""
        wrapper = Cover(CoverProto(aggregate="orders"))
        assert wrapper.domain() == "orders"

    def test_domain_returns_unknown_for_empty(self) -> None:
        """domain returns UNKNOWN_DOMAIN for empty domain."""
        wrapper = Cover(CoverProto())
        assert wrapper.domain() == UNKNOWN_DOMAIN

    def test_root_uuid_returns_uuid(self) -> None:
        """root_uuid returns Python UUID."""
        test_uuid = PyUUID("deadbeef-dead-beef-dead-beefdeadbeef")
        proto = CoverProto()
        proto.root.CopyFrom(uuid_to_proto(test_uuid))
        wrapper = Cover(proto)
        assert wrapper.root_uuid() == test_uuid

    def test_root_uuid_returns_none_when_not_set(self) -> None:
        """root_uuid returns None when root not set."""
        wrapper = Cover(CoverProto())
        assert wrapper.root_uuid() is None

    def test_root_uuid_returns_none_for_invalid_bytes(self) -> None:
        """root_uuid returns None for invalid UUID bytes."""
        proto = CoverProto()
        proto.root.value = b"invalid"
        wrapper = Cover(proto)
        assert wrapper.root_uuid() is None

    def test_root_id_hex_returns_hex(self) -> None:
        """root_id_hex returns hex string."""
        test_uuid = PyUUID("12345678-1234-5678-1234-567812345678")
        proto = CoverProto()
        proto.root.CopyFrom(uuid_to_proto(test_uuid))
        wrapper = Cover(proto)
        assert wrapper.root_id_hex() == test_uuid.bytes.hex()

    def test_root_id_hex_returns_empty_when_not_set(self) -> None:
        """root_id_hex returns empty string when root not set."""
        wrapper = Cover(CoverProto())
        assert wrapper.root_id_hex() == ""

    def test_edition_returns_name(self) -> None:
        """edition returns edition name."""
        proto = CoverProto()
        proto.edition = "speculative"
        wrapper = Cover(proto)
        assert wrapper.edition() == "speculative"

    def test_edition_returns_none_when_not_set(self) -> None:
        """edition returns None when not set."""
        wrapper = Cover(CoverProto())
        assert wrapper.edition() is None

    def test_routing_key_returns_domain(self) -> None:
        """routing_key returns the domain."""
        wrapper = Cover(CoverProto(aggregate="payments"))
        assert wrapper.routing_key() == "payments"

    def test_cache_key_format(self) -> None:
        """cache_key returns edition:domain:root_hex format."""
        test_uuid = PyUUID("12345678-1234-5678-1234-567812345678")
        proto = CoverProto(aggregate="inventory")
        proto.root.CopyFrom(uuid_to_proto(test_uuid))
        wrapper = Cover(proto)
        # No edition set → empty prefix
        expected = f":inventory:{test_uuid.bytes.hex()}"
        assert wrapper.cache_key() == expected


class TestQueryW:
    """Tests for Query wrapper class."""

    def test_constructor_accepts_proto(self) -> None:
        """Wrapper accepts Query proto in constructor."""
        proto = QueryProto()
        wrapper = Query(proto)
        assert wrapper.proto() is proto

    def test_domain_returns_domain_from_cover(self) -> None:
        """domain returns domain from embedded cover."""
        proto = QueryProto()
        proto.cover.aggregate = "shipping"
        wrapper = Query(proto)
        assert wrapper.domain() == "shipping"


class TestEventPageW:
    """Tests for EventPage wrapper class."""

    def test_constructor_accepts_proto(self) -> None:
        """Wrapper accepts EventPage proto in constructor."""
        proto = EventPageProto(sequence=SequenceProto(sequence=5))
        wrapper = EventPage(proto)
        assert wrapper.proto() is proto

    def test_decode_typed_returns_message(self) -> None:
        """decode_typed returns decoded message when class matches the page's type URL."""
        cover = CoverProto(aggregate="test", edition="abc")
        proto = EventPageProto(sequence=SequenceProto(sequence=1))
        proto.event.Pack(cover)
        wrapper = EventPage(proto)

        result = wrapper.decode_typed(CoverProto)
        assert result is not None
        assert result.aggregate == "test"
        assert result.edition == "abc"

    def test_decode_typed_returns_none_for_mismatch(self) -> None:
        """decode_typed returns None when the page's type URL doesn't match the class."""
        cover = CoverProto(aggregate="test")
        proto = EventPageProto(sequence=SequenceProto(sequence=1))
        proto.event.Pack(cover)
        wrapper = EventPage(proto)

        # Mismatch: page carries Cover, ask for EventBookProto.
        result = wrapper.decode_typed(EventBookProto)
        assert result is None

    def test_decode_typed_returns_none_when_no_event(self) -> None:
        """decode_typed returns None when the page has no event payload."""
        wrapper = EventPage(EventPageProto(sequence=SequenceProto(sequence=1)))
        result = wrapper.decode_typed(CoverProto)
        assert result is None

    def test_decode_typed_raises_decode_error_for_undecodable_payload(self) -> None:
        """A payload whose type matches but whose bytes do not decode raises
        the decoder's DecodeError: it is no mismatch, so no None."""
        proto = EventPageProto(sequence=SequenceProto(sequence=1))
        proto.event.type_url = "type.googleapis.com/io.angzarr.v1.Cover"
        proto.event.value = b"\xff\xff\xff\xff"
        with pytest.raises(DecodeError):
            EventPage(proto).decode_typed(CoverProto)

    def test_decode_typed_propagates_an_unpack_failure(self, monkeypatch) -> None:
        """Whatever Unpack raises reaches the caller: nothing is swallowed."""
        proto = EventPageProto(sequence=SequenceProto(sequence=1))
        proto.event.Pack(CoverProto(aggregate="x"))

        def boom(self, _msg):
            raise RuntimeError("decoding failed")

        monkeypatch.setattr(type(proto.event), "Unpack", boom)
        with pytest.raises(RuntimeError, match="decoding failed"):
            EventPage(proto).decode_typed(CoverProto)

    def test_decode_typed_returns_none_when_unpack_reports_a_mismatch(
        self, monkeypatch
    ) -> None:
        """Unpack returning False is a mismatch: None, never an empty message."""
        proto = EventPageProto(sequence=SequenceProto(sequence=1))
        proto.event.Pack(CoverProto(aggregate="x"))
        monkeypatch.setattr(type(proto.event), "Unpack", lambda self, _msg: False)
        assert EventPage(proto).decode_typed(CoverProto) is None


class TestCommandPageW:
    """Tests for CommandPage wrapper class."""

    def test_constructor_accepts_proto(self) -> None:
        """Wrapper accepts CommandPage proto in constructor."""
        proto = CommandPageProto()
        wrapper = CommandPage(proto)
        assert wrapper.proto() is proto


class TestCommandResponseW:
    """Tests for CommandResult wrapper class."""

    def test_constructor_accepts_proto(self) -> None:
        """Wrapper accepts CommandResult proto in constructor."""
        proto = CommandResponseProto()
        wrapper = CommandResult(proto)
        assert wrapper.proto() is proto

    def test_events_book_returns_wrapped_event_book(self) -> None:
        """events_book returns EventBook when present."""
        proto = CommandResponseProto()
        proto.accepted.events.next_sequence.sequence = 5
        page = proto.accepted.events.pages.add()
        page.sequence.sequence = 1
        wrapper = CommandResult(proto)
        book = wrapper.events_book()
        assert book is not None
        assert isinstance(book, EventBook)
        assert book.next_sequence() == 5

    def test_events_book_returns_none_when_not_set(self) -> None:
        """events_book returns None when events not set."""
        wrapper = CommandResult(CommandResponseProto())
        assert wrapper.events_book() is None

    def test_events_returns_wrapped_pages_when_present(self) -> None:
        """events returns event pages as wrapped EventPage instances."""
        proto = CommandResponseProto()
        page1 = proto.accepted.events.pages.add()
        page1.sequence.sequence = 1
        page2 = proto.accepted.events.pages.add()
        page2.sequence.sequence = 2
        wrapper = CommandResult(proto)
        result = wrapper.events()
        assert len(result) == 2
        assert isinstance(result[0], EventPage)
        assert isinstance(result[1], EventPage)

    def test_events_returns_empty_when_not_set(self) -> None:
        """events returns empty list when events not set."""
        wrapper = CommandResult(CommandResponseProto())
        assert wrapper.events() == []


class TestEventBookWAdditional:
    """Additional EventBook coverage."""

    def test_is_empty_true_for_empty_book(self) -> None:
        assert EventBook(EventBookProto()).is_empty() is True

    def test_is_empty_false_with_pages(self) -> None:
        proto = EventBookProto()
        proto.pages.add().sequence.sequence = 1
        assert EventBook(proto).is_empty() is False

    def test_last_page_returns_last(self) -> None:
        proto = EventBookProto()
        proto.pages.add().sequence.sequence = 1
        proto.pages.add().sequence.sequence = 7
        page = EventBook(proto).last_page()
        assert page is not None
        assert page.proto().sequence.sequence == 7

    def test_last_page_none_when_empty(self) -> None:
        assert EventBook(EventBookProto()).last_page() is None

    def test_first_page_returns_first(self) -> None:
        proto = EventBookProto()
        proto.pages.add().sequence.sequence = 3
        proto.pages.add().sequence.sequence = 9
        page = EventBook(proto).first_page()
        assert page is not None
        assert page.proto().sequence.sequence == 3

    def test_first_page_none_when_empty(self) -> None:
        assert EventBook(EventBookProto()).first_page() is None

    def test_root_uuid_none_when_no_cover(self) -> None:
        assert EventBook(EventBookProto()).root_uuid() is None

    def test_root_uuid_invalid_bytes(self) -> None:
        proto = EventBookProto()
        proto.cover.root.value = b"too-short"
        assert EventBook(proto).root_uuid() is None

    def test_root_id_hex_from_cover(self) -> None:
        test_uuid = PyUUID("12345678-1234-5678-1234-567812345678")
        proto = EventBookProto()
        proto.cover.root.CopyFrom(uuid_to_proto(test_uuid))
        assert EventBook(proto).root_id_hex() == test_uuid.bytes.hex()

    def test_root_id_hex_empty_when_no_cover(self) -> None:
        assert EventBook(EventBookProto()).root_id_hex() == ""

    def test_edition_none_when_no_cover(self) -> None:
        assert EventBook(EventBookProto()).edition() is None

    def test_cover_wrapper_returns_empty_when_no_cover(self) -> None:
        cw = EventBook(EventBookProto()).cover()
        assert isinstance(cw, Cover)
        assert cw.domain() == UNKNOWN_DOMAIN


class TestCommandBookWAdditional:
    """Additional CommandBook coverage."""

    def test_first_command_returns_the_page(self) -> None:
        proto = CommandBookProto()
        proto.page.SetInParent()
        assert CommandBook(proto).first_command() is not None

    def test_first_command_none_when_empty(self) -> None:
        assert CommandBook(CommandBookProto()).first_command() is None

    def test_domain_unknown_when_no_cover(self) -> None:
        assert CommandBook(CommandBookProto()).domain() == UNKNOWN_DOMAIN

    def test_root_uuid_from_cover(self) -> None:
        test_uuid = PyUUID("12345678-1234-5678-1234-567812345678")
        proto = CommandBookProto()
        proto.cover.root.CopyFrom(uuid_to_proto(test_uuid))
        assert CommandBook(proto).root_uuid() == test_uuid

    def test_root_uuid_none_when_no_cover(self) -> None:
        assert CommandBook(CommandBookProto()).root_uuid() is None

    def test_root_uuid_none_for_invalid_bytes(self) -> None:
        proto = CommandBookProto()
        proto.cover.root.value = b"bad"
        assert CommandBook(proto).root_uuid() is None

    def test_edition_from_cover(self) -> None:
        proto = CommandBookProto()
        proto.cover.edition = "v1"
        assert CommandBook(proto).edition() == "v1"

    def test_edition_none_when_no_cover(self) -> None:
        assert CommandBook(CommandBookProto()).edition() is None

    def test_routing_key_is_domain(self) -> None:
        proto = CommandBookProto()
        proto.cover.aggregate = "orders"
        assert CommandBook(proto).routing_key() == "orders"

    def test_cache_key_with_root(self) -> None:
        # Audit #75: empty edition → empty leading segment, NOT literal "None".
        test_uuid = PyUUID("12345678-1234-5678-1234-567812345678")
        proto = CommandBookProto()
        proto.cover.aggregate = "orders"
        proto.cover.root.CopyFrom(uuid_to_proto(test_uuid))
        assert CommandBook(proto).cache_key() == f":orders:{test_uuid.bytes.hex()}"

    def test_cache_key_without_root(self) -> None:
        proto = CommandBookProto()
        proto.cover.aggregate = "orders"
        assert CommandBook(proto).cache_key() == ":orders:"

    def test_cache_key_matches_sibling_wrappers(self) -> None:
        # Audit #75: parity with Cover/EventBook formula across all book wrappers.
        from angzarr_client.wrappers import Cover

        proto = CommandBookProto()
        proto.cover.aggregate = "orders"
        proto.cover.edition = "alt"
        assert CommandBook(proto).cache_key() == Cover(proto.cover).cache_key()

    def test_cover_wrapper(self) -> None:
        proto = CommandBookProto()
        proto.cover.aggregate = "orders"
        assert CommandBook(proto).cover().domain() == "orders"

    def test_cover_wrapper_empty_when_no_cover(self) -> None:
        cw = CommandBook(CommandBookProto()).cover()
        assert cw.domain() == UNKNOWN_DOMAIN


class TestQueryWAdditional:
    """Additional Query coverage."""

    def test_domain_unknown_when_no_cover(self) -> None:
        assert Query(QueryProto()).domain() == UNKNOWN_DOMAIN

    def test_root_uuid_from_cover(self) -> None:
        test_uuid = PyUUID("12345678-1234-5678-1234-567812345678")
        proto = QueryProto()
        proto.cover.root.CopyFrom(uuid_to_proto(test_uuid))
        assert Query(proto).root_uuid() == test_uuid

    def test_root_uuid_none_when_no_cover(self) -> None:
        assert Query(QueryProto()).root_uuid() is None

    def test_root_uuid_none_for_invalid_bytes(self) -> None:
        proto = QueryProto()
        proto.cover.root.value = b"bad"
        assert Query(proto).root_uuid() is None

    def test_routing_key_is_domain(self) -> None:
        proto = QueryProto()
        proto.cover.aggregate = "inv"
        assert Query(proto).routing_key() == "inv"

    # Audit #81: edition / root_id_hex / cache_key parity with sibling wrappers.

    def test_edition_returns_value(self) -> None:
        proto = QueryProto()
        proto.cover.edition = "alt"
        assert Query(proto).edition() == "alt"

    def test_edition_none_when_unset(self) -> None:
        assert Query(QueryProto()).edition() is None

    def test_root_id_hex_returns_value(self) -> None:
        test_uuid = PyUUID("12345678-1234-5678-1234-567812345678")
        proto = QueryProto()
        proto.cover.root.CopyFrom(uuid_to_proto(test_uuid))
        assert Query(proto).root_id_hex() == test_uuid.bytes.hex()

    def test_root_id_hex_empty_when_no_cover(self) -> None:
        assert Query(QueryProto()).root_id_hex() == ""

    def test_cache_key_full_shape(self) -> None:
        test_uuid = PyUUID("12345678-1234-5678-1234-567812345678")
        proto = QueryProto()
        proto.cover.aggregate = "inv"
        proto.cover.edition = "alt"
        proto.cover.root.CopyFrom(uuid_to_proto(test_uuid))
        assert Query(proto).cache_key() == f"alt:inv:{test_uuid.bytes.hex()}"

    def test_cache_key_empty_edition_no_root(self) -> None:
        proto = QueryProto()
        proto.cover.aggregate = "inv"
        assert Query(proto).cache_key() == ":inv:"

    def test_cover_wrapper_returns_empty_when_no_cover(self) -> None:
        assert Query(QueryProto()).cover().domain() == UNKNOWN_DOMAIN

    def test_cover_wrapper_wraps_cover(self) -> None:
        proto = QueryProto()
        proto.cover.aggregate = "inv"
        assert Query(proto).cover().domain() == "inv"


class TestEventPageWAdditional:
    """Additional EventPage coverage."""

    def test_sequence_num_returns_page_sequence(self) -> None:
        proto = EventPageProto(sequence=SequenceProto(sequence=17))
        assert EventPage(proto).sequence_num() == 17

    def test_sequence_num_zero_when_unset(self) -> None:
        assert EventPage(EventPageProto()).sequence_num() == 0

    def test_type_url_returns_url(self) -> None:
        proto = EventPageProto(sequence=SequenceProto(sequence=1))
        proto.event.Pack(CoverProto(aggregate="x"))
        url = EventPage(proto).type_url()
        assert url is not None and url.endswith("/io.angzarr.v1.Cover")

    def test_type_url_none_when_no_event(self) -> None:
        assert (
            EventPage(EventPageProto(sequence=SequenceProto(sequence=1))).type_url()
            is None
        )

    def test_payload_returns_bytes(self) -> None:
        proto = EventPageProto(sequence=SequenceProto(sequence=1))
        proto.event.Pack(CoverProto(aggregate="x"))
        payload = EventPage(proto).payload()
        assert isinstance(payload, (bytes, bytearray))

    def test_payload_none_when_no_event(self) -> None:
        assert (
            EventPage(EventPageProto(sequence=SequenceProto(sequence=1))).payload()
            is None
        )

    def test_decode_typed_returns_message(self) -> None:
        proto = EventPageProto(sequence=SequenceProto(sequence=1))
        proto.event.Pack(CoverProto(aggregate="zzz"))
        result = EventPage(proto).decode_typed(CoverProto)
        assert result is not None and result.aggregate == "zzz"

    def test_decode_typed_none_when_no_event(self) -> None:
        assert (
            EventPage(EventPageProto(sequence=SequenceProto(sequence=1))).decode_typed(
                CoverProto
            )
            is None
        )


class TestCommandPageWAdditional:
    """Additional CommandPage coverage."""

    def test_type_url_returns_url(self) -> None:
        proto = CommandPageProto()
        proto.payload.Pack(CoverProto(aggregate="x"))
        url = CommandPage(proto).type_url()
        assert url is not None and url.endswith("/io.angzarr.v1.Cover")

    def test_type_url_none_when_no_body(self) -> None:
        assert CommandPage(CommandPageProto()).type_url() is None

    def test_type_url_none_when_page_has_no_payload(self) -> None:
        """A page carrying only its ids (no payload) has no type URL: the
        payload's presence, not the page's, decides."""
        proto = CommandPageProto()
        proto.command_id.value = b"\x01" * 16
        assert CommandPage(proto).type_url() is None

    def test_payload_returns_bytes(self) -> None:
        proto = CommandPageProto()
        proto.payload.Pack(CoverProto(aggregate="x"))
        assert (
            CommandPage(proto).payload()
            == CoverProto(aggregate="x").SerializeToString()
        )

    def test_payload_none_when_no_body(self) -> None:
        assert CommandPage(CommandPageProto()).payload() is None


class TestWrapperAttributeAccess:
    """Tests for delegated attribute access to underlying proto."""

    def test_event_book_w_delegates_proto_fields(self) -> None:
        """EventBook allows access to proto fields via wrapper."""
        proto = EventBookProto()
        proto.next_sequence.sequence = 10
        wrapper = EventBook(proto)
        # Direct proto access still works
        assert wrapper.proto().next_sequence.sequence == 10

    def test_cover_w_delegates_proto_fields(self) -> None:
        """Cover allows access to proto fields via wrapper."""
        proto = CoverProto(aggregate="test", edition="abc")
        wrapper = Cover(proto)
        # Direct proto access still works
        assert wrapper.proto().aggregate == "test"
        assert wrapper.proto().edition == "abc"


class TestPageSelectionAndEditionEdges:
    def test_edition_none_when_present_but_unnamed(self) -> None:
        proto = CoverProto(aggregate="orders", edition="")
        assert proto.HasField("edition")
        assert Cover(proto).edition() is None

    def test_last_page_is_final_of_three(self) -> None:
        proto = EventBookProto()
        proto.pages.extend(
            [EventPageProto(sequence=SequenceProto(sequence=s)) for s in (1, 2, 3)]
        )
        last = EventBook(proto).last_page()
        assert last is not None
        assert last.proto().sequence.sequence == 3

    def test_command_response_events_wrap_each_page(self) -> None:
        proto = CommandResponseProto()
        proto.accepted.events.pages.extend(
            [EventPageProto(sequence=SequenceProto(sequence=s)) for s in (7, 8)]
        )
        events = CommandResult(proto).events()
        assert [e.proto().sequence.sequence for e in events] == [7, 8]
