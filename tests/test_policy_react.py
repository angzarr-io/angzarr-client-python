"""A policy's dispatch on ``PolicyService.React`` and ``ReactToRefusal``
(decision 14.118; angzarr-project docs/design/policies.md), against the
Rust router's behaviour (angzarr-router ``policy.rs``), the reference.

Why these tests exist: a policy's refusal callback now answers OUTPUTS
(decision 14.140), each naming its cause (14.141), where it once answered
one fact for its source; and every React output must name the handed event
that caused it, or the coordinator cannot derive its id or address a
refusal back. These pin both, and the ``ANGZARR_REASON_NO_REFUSAL_HANDLER``
a policy without a callback answers.
"""

from __future__ import annotations

import pytest

from angzarr_client.proto.io.angzarr.component.v1 import policy_pb2 as cpb
from angzarr_client.proto.io.angzarr.v1 import reason_args, types_pb2
from angzarr_client.router import (
    Bug,
    CodedError,
    PolicyDispatch,
    Refused,
    Router,
    command,
    fact,
    pack,
)
from angzarr_client.router.errors import NO_REFUSAL_HANDLER, UNHANDLED_HANDLER_ERROR
from tests.router.gen import order_pb2

DESTINATION = types_pb2.UUID(value=b"\x01" * 16)
SOURCE = types_pb2.UUID(value=b"\x02" * 16)


def _page(message, sequence: int, sub: int = 0) -> types_pb2.EventPage:
    return types_pb2.EventPage(
        event=pack(message), sequence=types_pb2.Sequence(sequence=sequence, sub=sub)
    )


def _book(*pages) -> types_pb2.EventBook:
    cover = types_pb2.Cover(aggregate="order", root=SOURCE)
    return types_pb2.EventBook(cover=cover, pages=pages)


def _reserving(seen: list | None = None) -> PolicyDispatch:
    """A policy that reserves stock for each placed item, and on a refusal
    of its reservation both requests a hold and tells the source."""

    def placed(event, ctx):
        if seen is not None:
            seen.append(ctx)
        return [command(DESTINATION, order_pb2.ReserveStock(item="apple"))]

    def refused(command_payload, refusal, ctx):
        if seen is not None:
            seen.append((command_payload, refusal, ctx))
        return [
            command(DESTINATION, order_pb2.StockHoldRequested(item="apple")),
            fact(SOURCE, order_pb2.StockShort(item="apple")),
        ]

    return (
        PolicyDispatch("OrderFulfillment", "inventory")
        .on_event("order", "orders.v1.OrderPlaced", placed)
        .sending("orders.v1.ReserveStock", "orders.v1.StockShort")
        .on_refused(refused)
    )


def _refused_command(trigger_sequence: int) -> types_pb2.RefusedCommand:
    """A refusal of the policy's ReserveStock, sent for the trigger event at
    ``trigger_sequence`` of a two-page source book."""
    sent = types_pb2.CommandBook(
        cover=types_pb2.Cover(aggregate="inventory", root=DESTINATION),
        page=types_pb2.CommandPage(payload=pack(order_pb2.ReserveStock(item="apple"))),
    )
    sent.page.produced.causation.sequence.sequence = trigger_sequence
    sent.page.produced.component = "OrderFulfillment"
    return types_pb2.RefusedCommand(
        trigger=_book(
            _page(order_pb2.OrderPlaced(), 4), _page(order_pb2.OrderPlaced(), 5)
        ),
        command=sent,
        refusal=pack(order_pb2.ItemOutOfStock(item="apple", on_hand=0)),
    )


def test_react_answers_each_output_naming_the_event_that_caused_it():
    # A two-page book: each page's outputs name that page, part included,
    # so batching keeps each output's derived id (policies.md §1).
    response = _reserving().react(
        cpb.ReactRequest(
            events=_book(
                _page(order_pb2.OrderPlaced(), 3),
                _page(order_pb2.OrderPlaced(), 4, sub=1),
            )
        )
    )
    assert [o.cause for o in response.outputs] == [
        types_pb2.Sequence(sequence=3),
        types_pb2.Sequence(sequence=4, sub=1),
    ]
    assert all(o.WhichOneof("body") == "command" for o in response.outputs)
    assert all(o.root == DESTINATION for o in response.outputs)


def test_react_answers_nothing_for_an_undeclared_event_or_a_meta_event():
    # Only declared types react (C-0051, C-0710); a meta-event is never
    # business code's (decision 14.106).
    meta = types_pb2.EventPage(sequence=types_pb2.Sequence(sequence=2))
    meta.meta_event.ended.SetInParent()
    response = _reserving().react(
        cpb.ReactRequest(events=_book(_page(order_pb2.ItemAdded(item="x"), 1), meta))
    )
    assert list(response.outputs) == []


def test_react_to_refusal_answers_outputs_caused_by_the_trigger():
    # Decision 14.140: the refusal callback answers as React does, commands
    # and facts to any aggregate its sends lists, each caused by the trigger
    # event its refused command's provenance names (14.141): here page 5 of
    # the two the trigger book holds.
    seen: list = []
    response = _reserving(seen).react_to_refusal(_refused_command(5))
    assert [o.WhichOneof("body") for o in response.outputs] == ["command", "fact"]
    assert [o.cause for o in response.outputs] == [types_pb2.Sequence(sequence=5)] * 2
    assert response.outputs[1].root == SOURCE
    payload, refusal, ctx = seen[0]
    assert payload.type_url == "/orders.v1.ReserveStock"
    assert refusal.type_url == "/orders.v1.ItemOutOfStock"
    assert ctx.trigger.sequence.sequence == 5
    assert ctx.command.cover.aggregate == "inventory"


def test_react_to_refusal_without_a_callback_is_no_refusal_handler():
    # C-0670: there is no pass-through and no policy that declines.
    policy = PolicyDispatch("Bare", "inventory").on_event(
        "order", "orders.v1.OrderPlaced", lambda e, c: []
    )
    with pytest.raises(CodedError) as err:
        policy.react_to_refusal(_refused_command(4))
    assert err.value.code == NO_REFUSAL_HANDLER
    assert err.value.extras == {reason_args.COMMAND_TYPE: "/orders.v1.ReserveStock"}


def test_a_refusal_raised_by_a_policy_is_a_bug():
    # Only a command may refuse (C-0875): a policy raising one is a bug
    # whose cause is the refusal's type.
    def refusing(event, ctx):
        raise Refused(order_pb2.ItemOutOfStock(item="x"))

    policy = PolicyDispatch("P", "inventory").on_event(
        "order", "orders.v1.OrderPlaced", refusing
    )
    with pytest.raises(CodedError) as err:
        policy.react(cpb.ReactRequest(events=_book(_page(order_pb2.OrderPlaced(), 1))))
    assert err.value.code == UNHANDLED_HANDLER_ERROR
    assert err.value.extras[reason_args.CAUSE] == "orders.v1.ItemOutOfStock"


def test_a_failing_refusal_callback_is_a_bug():
    # A failing callback is a policy bug, dead-lettered by the coordinator
    # (C-0854): the router answers it coded, with the handler's cause.
    def failing(command_payload, refusal, ctx):
        raise Bug("STOCK_LEDGER_DOWN")

    policy = _reserving().on_refused(failing)
    with pytest.raises(CodedError) as err:
        policy.react_to_refusal(_refused_command(4))
    assert err.value.extras[reason_args.CAUSE] == "STOCK_LEDGER_DOWN"


def test_the_router_routes_react_and_react_to_refusal_to_the_policy():
    # The router hands each verb to its policy, and React's sources are the
    # aggregates of the events it names (input_aggregates).
    policy = _reserving()
    router = Router()
    router.register_policy(policy)
    assert policy.input_aggregates == ["order"]
    answered = router.dispatch_react(
        cpb.ReactRequest(events=_book(_page(order_pb2.OrderPlaced(), 1)))
    )
    assert len(answered.outputs) == 1
    assert len(router.dispatch_react_to_refusal(_refused_command(4)).outputs) == 2
