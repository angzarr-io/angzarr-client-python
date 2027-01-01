"""UpcasterDispatch: an upcaster's rules, answered keyed by sequence or
NoSequence, never by position (decisions 14.96 and 14.97), one for one and
described by the types each takes and produces (14.155).

Why it exists: the coordinator splices each answer back into the stream by its
key and refuses any other shape, and routes only the payloads a described
rule takes.
"""

from __future__ import annotations

import pytest
from google.protobuf import any_pb2

from angzarr import describe
from angzarr.proto.io.angzarr.component.v1 import upcaster_pb2 as cpb
from angzarr.proto.io.angzarr.v1 import types_pb2
from angzarr.router import (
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
            "orders.v2.ItemAdded",
            lambda any: typed("orders.v2.ItemAdded", any.value[0]),
        )
        .rule(
            "orders.v2.ItemAdded",
            "orders.v3.ItemAdded",
            lambda any: typed("orders.v3.ItemAdded", any.value[0]),
        )
    )


def of_event(sequence: int, event: any_pb2.Any) -> cpb.UpcastRequest:
    page = types_pb2.EventPage(
        event=event, sequence=types_pb2.Sequence(sequence=sequence)
    )
    return of_pages(page)


def of_pages(*pages: types_pb2.EventPage) -> cpb.UpcastRequest:
    return cpb.UpcastRequest(events=types_pb2.EventBook(pages=pages))


def upcast(sequence: int, payload: any_pb2.Any) -> cpb.UpcastPayload:
    return cpb.UpcastPayload(
        sequence=types_pb2.Sequence(sequence=sequence), payload=payload
    )


def lone(payload: any_pb2.Any) -> cpb.UpcastRequest:
    return cpb.UpcastRequest(lone_payload=payload)


def failing(request: cpb.UpcastRequest, upcaster: UpcasterDispatch) -> CodedError:
    with pytest.raises(CodedError) as err:
        upcaster.answer(request)
    return err.value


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
        "orders.v1.Note",
        lambda any: typed("orders.v1.Note", any.value[0] + 1),
    )
    assert reencoding.upcast(typed("orders.v1.Note", 1)) == typed("orders.v1.Note", 2)
    cycling = (
        UpcasterDispatch("u", "order")
        .rule("a.A", "a.B", lambda any: typed("a.B", any.value[0] + 1))
        .rule("a.B", "a.A", lambda any: typed("a.A", any.value[0] + 1))
    )
    assert cycling.upcast(typed("a.A", 0)) == typed("a.A", 2)


@pytest.mark.parametrize("sequence", [7, 0])
def test_an_event_is_answered_keyed_by_its_sequence(sequence):
    # Decision 14.96: the coordinator matches answers to events by key.
    request = of_event(sequence, typed("orders.v1.ItemAdded", 1))
    assert order_upcaster().answer(request) == cpb.UpcastResponse(
        payloads=[upcast(sequence, typed("orders.v3.ItemAdded", 1))]
    )


def test_the_events_of_one_book_are_answered_in_one_message():
    # One message for each event is what made a long history dear; and an answer
    # left out fails the whole load at the coordinator.
    pages = [
        of_event(at, typed("orders.v1.ItemAdded", at)).events.pages[0]
        for at in (2, 5, 6)
    ]
    assert order_upcaster().answer(of_pages(*pages)) == cpb.UpcastResponse(
        payloads=[upcast(at, typed("orders.v3.ItemAdded", at)) for at in (2, 5, 6)]
    )


def test_a_lone_payload_is_answered_keyed_no_sequence():
    # Decision 14.97: a command or fact payload has no stream sequence; its
    # answer is keyed no_sequence, the one key the coordinator takes for it.
    answer = order_upcaster().answer(lone(typed("orders.v1.ItemAdded", 9)))
    lone_answer = cpb.UpcastPayload(
        no_sequence=cpb.NoSequence(), payload=typed("orders.v3.ItemAdded", 9)
    )
    assert answer == cpb.UpcastResponse(payloads=[lone_answer])


def test_a_meta_event_is_never_upcast():
    page = types_pb2.EventPage(sequence=types_pb2.Sequence(sequence=2))
    page.meta_event.ended.SetInParent()
    assert order_upcaster().answer(of_pages(page)) == cpb.UpcastResponse()


@pytest.mark.parametrize(
    "build", [lambda payload: of_event(0, payload), lone], ids=["event", "lone"]
)
def test_a_payload_in_a_format_it_cannot_read_is_not_upcast(build):
    # Its rule would decode nonsense, and the stream would hold it for good.
    request = build(typed("orders.v1.ItemAdded", 1))
    held = request.events.pages[0] if request.HasField("events") else request
    held.serialization.format = "json"
    err = failing(request, order_upcaster())
    assert err.code == "ANGZARR_REASON_FORMAT_UNSUPPORTED"


def test_a_failing_rule_fails_the_request_as_a_bug():
    # A rule that fails is a rule bug (decision 14.37): the whole request
    # fails INTERNAL ANGZARR_REASON_UNHANDLED_HANDLER_ERROR, for pages and
    # for a lone payload alike, and nothing of it is answered.
    def boom(_any):
        raise UnclassifiedError("boom")

    upcaster = UpcasterDispatch("u", "order").rule(
        "orders.v1.ItemAdded", "orders.v3.ItemAdded", boom
    )
    err = failing(of_event(0, typed("orders.v1.ItemAdded", 1)), upcaster)
    assert (err.code, err.grpc) == (UNHANDLED, GrpcCode.INTERNAL)
    err = failing(lone(typed("orders.v1.ItemAdded", 1)), upcaster)
    assert (err.code, err.grpc) == (UNHANDLED, GrpcCode.INTERNAL)


def test_accessors_report_name_and_aggregate():
    # The host and logs read them; a swapped or lost field would describe
    # another aggregate.
    u = order_upcaster()
    assert (u.name, u.aggregate) == ("order-upcaster", "order")


def test_the_upcaster_describes_its_rules():
    # Decision 14.155: the sidecar answers Describe with its rules, so the
    # coordinator can check them and route only the payloads they take. The
    # description names the component the upcaster is part of (never the
    # upcaster's own name, which would be refused
    # ANGZARR_REASON_UPCASTER_NOT_ITS_COMPONENT) and each rule, in type order.
    described = order_upcaster().descriptor("Order", "order-7")
    assert described == types_pb2.ComponentDescriptor(
        name="Order",
        program_version="order-7",
        upcaster=types_pb2.UpcasterDescriptor(
            component="Order",
            rules=[
                types_pb2.UpcastRule(
                    from_type="orders.v1.ItemAdded", to_type="orders.v2.ItemAdded"
                ),
                types_pb2.UpcastRule(
                    from_type="orders.v2.ItemAdded", to_type="orders.v3.ItemAdded"
                ),
            ],
        ),
    )


def test_a_rule_may_answer_a_message_packed_under_the_bare_prefix():
    # Python's handlers answer messages and the router packs them; a rule
    # is business code too. Its answer is packed as the router packs every
    # payload ("/" + full name), so the coordinator reads the type it
    # declared.
    note = types_pb2.Cover(aggregate="current")
    u = UpcasterDispatch("u", "order").rule(
        "orders.v1.Old", types_pb2.Cover.DESCRIPTOR.full_name, lambda _any: note
    )
    assert u.upcast(typed("orders.v1.Old", 0)) == pack(note)


def test_an_upcaster_is_of_the_upcaster_kind_and_describe_refuses_it():
    # Decision 14.155: an upcaster is COMPONENT_KIND_UPCASTER, a sidecar's
    # kind. describe() builds a business process's descriptor, named for
    # the table; an upcaster's must name its component instead, so it is
    # built by descriptor(component, program_version) alone.
    u = order_upcaster()
    assert u.kind == types_pb2.COMPONENT_KIND_UPCASTER
    with pytest.raises(TypeError):
        describe(u)
