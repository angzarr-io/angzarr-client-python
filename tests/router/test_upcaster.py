"""UpcasterDispatch: an upcaster's rules, answered keyed by sequence or
NoSequence, never by position (decisions 14.96 and 14.97), split into parts
(14.123) and described by their from and to types (14.155).

Why it exists: the coordinator splices each answer back into the book by its
key and refuses any other shape, and routes only the payloads a described
rule takes. Each test below is one of angzarr-router's
``crates/angzarr-router/src/upcaster.test.rs``, the reference, ported one for
one, saying what it catches; the Python-only ones follow, marked so.
"""

from __future__ import annotations

import pytest
from google.protobuf import any_pb2

from angzarr_client import describe
from angzarr_client.proto.io.angzarr.component.v1 import upcaster_pb2 as cpb
from angzarr_client.proto.io.angzarr.v1 import types_pb2
from angzarr_client.router import (
    CodedError,
    GrpcCode,
    UnclassifiedError,
    UpcasterDispatch,
    pack,
)

UNHANDLED = "ANGZARR_REASON_UNHANDLED_HANDLER_ERROR"


def typed(fq: str, value: int) -> any_pb2.Any:
    return any_pb2.Any(type_url="/" + fq, value=bytes([value]))


def order_upcaster() -> UpcasterDispatch:
    """v1 to v2, then v2 to v3, each keeping the payload's bytes; v3 is current."""
    return (
        UpcasterDispatch("order-upcaster", "order")
        .rule(
            "orders.v1.ItemAdded",
            ["orders.v2.ItemAdded"],
            lambda any: typed("orders.v2.ItemAdded", any.value[0]),
        )
        .rule(
            "orders.v2.ItemAdded",
            ["orders.v3.ItemAdded"],
            lambda any: typed("orders.v3.ItemAdded", any.value[0]),
        )
    )


def pages(*events: types_pb2.EventPage) -> cpb.UpcastRequest:
    return cpb.UpcastRequest(aggregate="order", pages=cpb.UpcastPages(events=events))


def lone(payload: any_pb2.Any) -> cpb.UpcastRequest:
    return cpb.UpcastRequest(aggregate="order", lone_payload=payload)


def sequenced_event_page(seq: int, event: any_pb2.Any) -> types_pb2.EventPage:
    return types_pb2.EventPage(event=event, sequence=types_pb2.Sequence(sequence=seq))


def keyed(sequence: int, payload: any_pb2.Any | None) -> cpb.Upcasted:
    answer = cpb.Upcasted(sequence=types_pb2.Sequence(sequence=sequence))
    if payload is not None:
        answer.payload.CopyFrom(payload)
    return answer


def part(
    sequence: int, sub: int, sub_count: int | None, payload: any_pb2.Any
) -> cpb.Upcasted:
    at = types_pb2.Sequence(sequence=sequence, sub=sub)
    if sub_count is not None:
        at.sub_count = sub_count
    return cpb.Upcasted(sequence=at, payload=payload)


def failing(request: cpb.UpcastRequest, upcaster: UpcasterDispatch) -> CodedError:
    with pytest.raises(CodedError) as err:
        upcaster.dispatch(request)
    return err.value


# --- upcaster.test.rs, one for one -------------------------------------------


def test_a_payload_is_brought_through_every_rule_its_type_reaches():
    # A payload two shapes old must reach the current one: v1 through the
    # v1 rule AND the v2 rule. Stopping after the first rule would hand the
    # coordinator a v2, a type no chain ends in.
    u = order_upcaster()
    assert u.upcast(typed("orders.v1.ItemAdded", 4)) == typed("orders.v3.ItemAdded", 4)
    assert u.upcast(typed("orders.v2.ItemAdded", 5)) == typed("orders.v3.ItemAdded", 5)
    assert u.upcast(typed("orders.v3.ItemAdded", 6)) == typed(
        "orders.v3.ItemAdded", 6
    ), "current: as is"


def test_each_rule_runs_at_most_once():
    # A rule re-encoding its own type, or rules that cycle, must end: each
    # rule runs at most once per payload, or the upcaster never answers.
    reencoding = UpcasterDispatch("u", "order").rule(
        "orders.v1.Note",
        ["orders.v1.Note"],
        lambda any: typed("orders.v1.Note", any.value[0] + 1),
    )
    assert reencoding.upcast(typed("orders.v1.Note", 1)) == typed("orders.v1.Note", 2)
    cycling = (
        UpcasterDispatch("u", "order")
        .rule("a.A", ["a.B"], lambda any: typed("a.B", any.value[0] + 1))
        .rule("a.B", ["a.A"], lambda any: typed("a.A", any.value[0] + 1))
    )
    assert cycling.upcast(typed("a.A", 0)) == typed("a.A", 2)


def test_a_streams_pages_are_answered_keyed_by_sequence():
    # Decision 14.96: the coordinator matches answers to pages by key, never
    # by position, so each page's own sequence must key its answer, in the
    # request's order, whatever the sequences are.
    answer = order_upcaster().dispatch(
        pages(
            sequenced_event_page(7, typed("orders.v1.ItemAdded", 1)),
            sequenced_event_page(3, typed("orders.v3.ItemAdded", 2)),
        )
    )
    assert list(answer.pages) == [
        keyed(7, typed("orders.v3.ItemAdded", 1)),
        keyed(3, typed("orders.v3.ItemAdded", 2)),
    ]


def test_a_meta_event_page_is_answered_with_no_payload():
    # A meta-event is never upcast, but every requested sequence must have
    # its entry or the coordinator reads the answer as a rule bug: it is
    # answered keyed by its sequence with no payload.
    fork = types_pb2.EventPage(
        meta_event=types_pb2.MetaEvent(), sequence=types_pb2.Sequence(sequence=2)
    )
    answer = order_upcaster().dispatch(pages(fork))
    assert list(answer.pages) == [keyed(2, None)]


def test_a_lone_payload_is_answered_keyed_no_sequence():
    # Decision 14.97: a command or fact payload has no stream sequence; its
    # answer is keyed no_sequence, the one key the coordinator takes for it.
    answer = order_upcaster().dispatch(lone(typed("orders.v1.ItemAdded", 9)))
    assert list(answer.pages) == [
        cpb.Upcasted(
            no_sequence=cpb.NoSequence(), payload=typed("orders.v3.ItemAdded", 9)
        )
    ]


def test_a_request_with_no_input_answers_none():
    # Nothing asked, nothing answered: never an invented entry.
    assert list(order_upcaster().dispatch(cpb.UpcastRequest()).pages) == []


def test_a_failing_rule_fails_the_request_as_a_bug():
    # A rule that fails is a rule bug (decision 14.37): the whole request
    # fails INTERNAL ANGZARR_REASON_UNHANDLED_HANDLER_ERROR, for pages and
    # for a lone payload alike, and nothing of it is answered.
    def boom(_any):
        raise UnclassifiedError("boom")

    upcaster = UpcasterDispatch("u", "order").rule(
        "orders.v1.ItemAdded", ["orders.v3.ItemAdded"], boom
    )
    err = failing(
        pages(sequenced_event_page(0, typed("orders.v1.ItemAdded", 1))), upcaster
    )
    assert (err.code, err.grpc) == (UNHANDLED, GrpcCode.INTERNAL)
    err = failing(lone(typed("orders.v1.ItemAdded", 1)), upcaster)
    assert (err.code, err.grpc) == (UNHANDLED, GrpcCode.INTERNAL)


def test_accessors_report_name_and_aggregate():
    # The host and logs read them; a swapped or lost field would describe
    # another aggregate.
    u = order_upcaster()
    assert (u.name, u.aggregate) == ("order-upcaster", "order")


def splitting_upcaster() -> UpcasterDispatch:
    """orders.v1.Batch splits into one v2 ItemAdded per byte of its value; v2
    is brought on to v3 by the order rules."""
    return order_upcaster().split_rule(
        "orders.v1.Batch",
        ["orders.v2.ItemAdded"],
        lambda any: [typed("orders.v2.ItemAdded", v) for v in any.value],
    )


def test_a_split_answers_its_parts_keyed_n_sub_with_the_count_on_part_zero():
    # Decision 14.123, upcasting.md §7: the parts are answered (n, 0),
    # (n, 1), ... in order, consecutive, part (n, 0) alone carrying the count,
    # and each part is brought on through the rules its own type reaches. The
    # coordinator's splice refuses any other shape, so the router must
    # produce exactly this one.
    answer = splitting_upcaster().dispatch(
        pages(
            sequenced_event_page(4, typed("orders.v1.Batch", 0)),
            sequenced_event_page(
                5, any_pb2.Any(type_url="/orders.v1.Batch", value=bytes([1, 2, 3]))
            ),
            sequenced_event_page(6, typed("orders.v1.ItemAdded", 9)),
        )
    )
    assert list(answer.pages) == [
        # A split into one part is no split: the plain key.
        keyed(4, typed("orders.v3.ItemAdded", 0)),
        part(5, 0, 3, typed("orders.v3.ItemAdded", 1)),
        part(5, 1, None, typed("orders.v3.ItemAdded", 2)),
        part(5, 2, None, typed("orders.v3.ItemAdded", 3)),
        keyed(6, typed("orders.v3.ItemAdded", 9)),
    ]
    assert not answer.pages[2].sequence.HasField("sub_count"), "only part 0 counts"


def test_a_split_into_no_parts_or_of_a_lone_payload_is_a_rule_bug():
    # A split into no parts would drop a stored event (a merge, which is
    # deferred), and a lone command or fact payload has no sequence to split
    # under: both are rule bugs (upcasting.md §5), never answered, caused by
    # the rule's source type with the parts it answered.
    empty = UpcasterDispatch("u", "order").split_rule(
        "orders.v1.Batch", ["orders.v2.ItemAdded"], lambda _any: []
    )
    err = failing(pages(sequenced_event_page(1, typed("orders.v1.Batch", 0))), empty)
    assert (err.code, err.grpc) == (UNHANDLED, GrpcCode.INTERNAL)
    assert err.extras == {"cause": "orders.v1.Batch", "cause.parts": "0"}
    err = failing(
        lone(any_pb2.Any(type_url="/orders.v1.Batch", value=bytes([1, 2]))),
        splitting_upcaster(),
    )
    assert (err.code, err.grpc) == (UNHANDLED, GrpcCode.INTERNAL)
    assert err.extras == {"cause": "orders.v1.Batch", "cause.parts": "2"}


def test_the_upcaster_describes_its_rules():
    # Decision 14.155: the sidecar answers Describe with its rules, so the
    # coordinator can check them and route only the payloads they take. The
    # description names the component the upcaster is part of (never the
    # upcaster's own name, which would be refused
    # ANGZARR_REASON_UPCASTER_NOT_ITS_COMPONENT), its aggregate, and each
    # rule, a split's every part type included, in type order.
    described = splitting_upcaster().descriptor("Order", "order-7")

    def rule(from_type: str, to_types: list[str]) -> types_pb2.UpcastRule:
        return types_pb2.UpcastRule(from_type=from_type, to_types=to_types)

    assert described == types_pb2.ComponentDescriptor(
        name="Order",
        rules_version="order-7",
        upcaster=types_pb2.UpcasterDescriptor(
            aggregate="order",
            rules=[
                rule("orders.v1.Batch", ["orders.v2.ItemAdded"]),
                rule("orders.v1.ItemAdded", ["orders.v2.ItemAdded"]),
                rule("orders.v2.ItemAdded", ["orders.v3.ItemAdded"]),
            ],
        ),
    )


# --- Python only ----------------------------------------------------------------


def test_a_rule_may_answer_a_message_packed_under_the_bare_prefix():
    # Python's handlers answer messages and the router packs them; a rule
    # is business code too. Its answer is packed as the router packs every
    # payload ("/" + full name), so the coordinator reads the type it
    # declared.
    note = types_pb2.Cover(aggregate="current")
    u = UpcasterDispatch("u", "order").rule(
        "orders.v1.Old", [types_pb2.Cover.DESCRIPTOR.full_name], lambda _any: note
    )
    assert u.upcast(typed("orders.v1.Old", 0)) == pack(note)
    splits = UpcasterDispatch("u", "order").split_rule(
        "orders.v1.Old", [types_pb2.Cover.DESCRIPTOR.full_name], lambda _any: [note]
    )
    assert splits.upcast_parts(typed("orders.v1.Old", 0)) == [pack(note)]


def test_an_upcaster_is_of_the_upcaster_kind_and_describe_refuses_it():
    # Decision 14.155: an upcaster is COMPONENT_KIND_UPCASTER, a sidecar's
    # kind. describe() builds a business process's descriptor, named for
    # the table; an upcaster's must name its component instead, so it is
    # built by descriptor(component, program_version) alone.
    u = order_upcaster()
    assert u.kind == types_pb2.COMPONENT_KIND_UPCASTER
    with pytest.raises(TypeError):
        describe(u)
