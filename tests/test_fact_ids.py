"""The id of a fact that its type's marked fields identify
(identity-and-streams.md section 3.3).

Why it exists: the id decides whether the same fact, told twice, is recorded
once. Another library makes it by the same rule, so each kind of value must be
written as the rule says, and what is not marked must not move it.
"""

from __future__ import annotations

import uuid

import pytest

from angzarr_client import (
    CommandHandlerClient,
    InvalidArgumentError,
)
from angzarr_client._ids import FACT_CORRELATION_NAMESPACE, marked_fact_id
from angzarr_client.helpers import uuid_to_proto
from angzarr_client.proto.io.angzarr.v1 import types_pb2

from .marked import RecordPriceSeen, RecordShipmentDispatch

ROOT = uuid.UUID("0192a6b0-0000-7000-8000-000000000001")
EXAMPLE = uuid.UUID("33ecc2df-174d-5372-8d49-102a75d4ef63")


def _book(message, **page) -> types_pb2.ReferenceBook:
    book = types_pb2.ReferenceBook(page=types_pb2.FactPage(**page))
    book.cover.aggregate = "order"
    book.cover.root.CopyFrom(uuid_to_proto(ROOT))
    book.page.payload.Pack(message, type_url_prefix="")
    if book.page.WhichOneof("provenance") is None:
        book.page.external.SetInParent()
    return book


def _id(message) -> uuid.UUID | None:
    book = _book(message)
    return marked_fact_id(book.cover, book.page.payload)


def _named(tail: str) -> uuid.UUID:
    """The id by the rule, its name written out: the stream and the type, then
    ``tail``, each marked field's number and value."""
    head = f"5:order,36:{ROOT},23:shop.v1.RecordPriceSeen,"
    return uuid.uuid5(FACT_CORRELATION_NAMESPACE, head + tail)


def test_the_specs_example_has_the_specs_id():
    assert _id(RecordPriceSeen(shop="north", day=3)) == EXAMPLE


def test_a_field_that_is_not_marked_does_not_move_the_id():
    assert _id(RecordPriceSeen(shop="north", day=3, cents=250)) == EXAMPLE


@pytest.mark.parametrize(
    ("parts", "tail"),
    [
        # A varint is unsigned: -1 is 2 to the 64th, less one.
        ({"day": -1}, "1:2,20:18446744073709551615,"),
        # What protobuf writes for a sint32, not the number it stands for.
        ({"change": -2}, "1:4,1:3,"),
        ({"at": 258}, "1:5,3:258,"),
        # 1.0 is the bits 0x3f800000.
        ({"ratio": 1.0}, "1:6,10:1065353216,"),
        ({"shop": "\u00e9"}, "1:1,2:\u00e9,"),
        # By ascending number, however the type declares them.
        ({"day": 1, "shop": "a"}, "1:1,1:a,1:2,1:1,"),
    ],
)
def test_each_kind_of_value_is_named_as_protobuf_writes_it(parts, tail):
    assert _id(RecordPriceSeen(**parts)) == _named(tail)


def test_a_message_is_named_by_its_bytes():
    seller = types_pb2.UUID(value=b"0123456789abcdef")
    assert _id(RecordPriceSeen(seller=seller)) == _named(
        "1:7,18:\n\x100123456789abcdef,"
    )


def test_with_no_marked_field_set_nothing_says_which_fact_it_is():
    assert _id(RecordPriceSeen(cents=250)) is None


# --- what the client sends --------------------------------------------------


class _Coordinator:
    def __init__(self) -> None:
        self.sent: list = []

    def Record(self, fact, timeout=None, metadata=None):
        self.sent.append(fact)

    def RecordSync(self, request, timeout=None, metadata=None):
        self.sent.append(request.fact)


@pytest.mark.parametrize("sync", [False, True])
def test_a_marked_fact_is_sent_with_its_id_and_the_callers_book_is_left(sync):
    coordinator = _Coordinator()
    client = CommandHandlerClient.from_stub(coordinator)
    book = _book(RecordPriceSeen(shop="north", day=3))
    if sync:
        client.record_sync(book, handlers=["totals"])
    else:
        client.record(book)
    assert coordinator.sent[0].page.fact_id.value == EXAMPLE.bytes
    assert book == _book(RecordPriceSeen(shop="north", day=3))


@pytest.mark.parametrize(
    "page",
    [
        {"external": types_pb2.FactOrigin(external_id="bank-1")},
        {"fact_id": uuid_to_proto(ROOT)},
        {"produced": types_pb2.Produced(component="c")},
    ],
)
def test_a_fact_that_something_else_identifies_is_sent_as_it_is(page):
    coordinator = _Coordinator()
    book = _book(RecordPriceSeen(shop="north", day=3), **page)
    CommandHandlerClient.from_stub(coordinator).record(book)
    assert coordinator.sent == [book]


def test_a_marked_fact_with_no_part_set_is_left_to_the_coordinator_to_refuse():
    coordinator = _Coordinator()
    CommandHandlerClient.from_stub(coordinator).record(_book(RecordPriceSeen()))
    assert not coordinator.sent[0].page.HasField("fact_id")


def test_a_fact_whose_type_marks_nothing_is_refused_before_it_is_sent():
    coordinator = _Coordinator()
    client = CommandHandlerClient.from_stub(coordinator)
    with pytest.raises(InvalidArgumentError) as refused:
        client.record(_book(RecordShipmentDispatch(shipment="s-1")))
    assert refused.value.code == "FACT_ID_MISSING"
    assert coordinator.sent == []
