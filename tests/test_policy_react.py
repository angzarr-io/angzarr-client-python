"""A policy's dispatch on ``PolicyService.React`` and ``HandleRefusal``
(decision 14.118; angzarr-project docs/design/policies.md), against the
Rust router's behaviour (angzarr-router ``policy.rs``), the reference.

Why these tests exist: every React output must name the event that caused it, or
the coordinator cannot derive its id or address a refusal back; and the refusal
of a command answers one fact for the aggregate whose event led to it, or
nothing. These pin both, and the ``ANGZARR_REASON_NO_REFUSAL_HANDLER`` a policy
without a callback answers.
"""

from __future__ import annotations

from uuid import UUID

import pytest

from angzarr.proto.io.angzarr.v1 import reason_args, types_pb2
from angzarr.router import (
    Bug,
    CodedError,
    PolicyDispatch,
    Refused,
    Router,
    StreamRoot,
    command,
    current_page,
    fact,
    pack,
)
from angzarr.router.errors import NO_REFUSAL_HANDLER, UNHANDLED_HANDLER_ERROR
from tests.router import contract as fx
from tests.router.gen import order_pb2

DESTINATION = types_pb2.UUID(value=b"\x01" * 16)
SOURCE = types_pb2.UUID(value=b"\x02" * 16)


def _page(message, sequence: int) -> types_pb2.EventPage:
    return types_pb2.EventPage(
        event=pack(message), sequence=types_pb2.Sequence(sequence=sequence)
    )


def _book(*pages) -> types_pb2.EventBook:
    cover = types_pb2.Cover(aggregate="order", root=SOURCE)
    return types_pb2.EventBook(cover=cover, pages=pages)


def _reserving(seen: list | None = None) -> PolicyDispatch:
    """A policy that reserves stock for each placed item, and on a refusal
    of its reservation tells the source."""

    def placed(event, ctx):
        if seen is not None:
            seen.append(ctx)
        return [command(DESTINATION, order_pb2.ReserveStock(item="apple"))]

    def refused(command_payload, refusal, ctx):
        if seen is not None:
            seen.append((command_payload, refusal, ctx, current_page()))
        return order_pb2.RecordStockUnavailable(item="apple")

    return (
        PolicyDispatch("OrderFulfillment")
        .on_event("order", "orders.v1.OrderPlaced", placed)
        .sending("orders.v1.ReserveStock", "orders.v1.RecordStockUnavailable")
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


def _reacted(policy, *pages) -> list:
    book = _book(*pages)
    return fx.dispatch(policy, fx.react_parts(book.cover, book.pages))


def test_react_answers_each_event_with_outputs_naming_it():
    # Each event is answered for itself, so an output's derived id does not
    # change with what else came in the same delivery (policies.md section 1).
    answers = _reacted(
        _reserving(),
        _page(order_pb2.OrderPlaced(), 3),
        _page(order_pb2.OrderPlaced(), 4),
    )
    assert [a.sequence.sequence for a in answers] == [3, 4]
    outputs = [output for answer in answers for output in answer.outputs]
    assert [o.cause.sequence for o in outputs] == [3, 4]
    assert all(o.WhichOneof("body") == "command" for o in outputs)
    assert all(o.cover == types_pb2.Cover(root=DESTINATION) for o in outputs)


def test_commands_and_facts_are_answered_in_the_order_they_were_returned():
    def placed(_event, _ctx):
        return [
            fact(DESTINATION, order_pb2.RecordStockHoldRequest(item="apple")),
            command(None, order_pb2.ReserveStock(item="apple")),
        ]

    policy = PolicyDispatch("P").on_event("order", "orders.v1.OrderPlaced", placed)
    (answer,) = _reacted(policy, _page(order_pb2.OrderPlaced(), 1))
    assert [o.WhichOneof("body") for o in answer.outputs] == ["fact", "command"]
    # A root that the author left out is the coordinator's to refuse.
    assert not answer.outputs[1].cover.HasField("root")


def test_react_answers_nothing_for_an_undeclared_event():
    (answer,) = _reacted(_reserving(), _page(order_pb2.ItemAdded(item="x"), 1))
    assert (list(answer.outputs), answer.sequence.sequence) == ([], 1)


def test_a_refusal_is_answered_with_the_one_fact_the_callback_returns():
    # The trigger is the event that the refused command's provenance names:
    # here the second of the two its book holds.
    seen: list = []
    answer = _reserving(seen).handle_refusal(_refused_command(5))
    assert answer.compensation == pack(order_pb2.RecordStockUnavailable(item="apple"))
    payload, refusal, ctx, page = seen[0]
    assert payload.type_url == "/orders.v1.ReserveStock"
    assert refusal.type_url == "/orders.v1.ItemOutOfStock"
    assert page.sequence.sequence == 5
    assert ctx.trigger.source_root == StreamRoot("order", UUID(bytes=SOURCE.value))
    assert ctx.command.cover.aggregate == "inventory"
    # The whole event, so what a compensation needs is not asked for again.
    assert ctx.event == pack(order_pb2.OrderPlaced())


def test_a_callback_may_answer_nothing():
    policy = _reserving().on_refused(lambda _command, _refusal, _ctx: None)
    assert not policy.handle_refusal(_refused_command(4)).HasField("compensation")


def test_the_event_of_a_deleted_stream_is_its_delete():
    # The event itself is gone for good: the callback must be able to tell.
    seen: list = []
    refused = _refused_command(4)
    del refused.trigger.pages[:]
    refused.trigger.pages.append(_page(types_pb2.StreamDeleted(), 6))
    _reserving(seen).handle_refusal(refused)
    assert seen[0][2].event.type_url == "/io.angzarr.v1.StreamDeleted"


def test_a_refusal_without_a_callback_is_no_refusal_handler():
    # C-0670: there is no pass-through and no policy that declines.
    with pytest.raises(CodedError) as err:
        PolicyDispatch("Bare").handle_refusal(_refused_command(4))
    assert err.value.code == NO_REFUSAL_HANDLER
    assert err.value.extras == {reason_args.COMMAND_TYPE: "/orders.v1.ReserveStock"}


def test_a_refusal_raised_by_a_policy_is_a_bug():
    # Only a command may refuse (C-0875): a policy raising one is a bug
    # whose cause is the refusal's type.
    def refusing(event, ctx):
        raise Refused(order_pb2.ItemOutOfStock(item="x"))

    policy = PolicyDispatch("P").on_event("order", "orders.v1.OrderPlaced", refusing)
    with pytest.raises(CodedError) as err:
        _reacted(policy, _page(order_pb2.OrderPlaced(), 1))
    assert err.value.code == UNHANDLED_HANDLER_ERROR
    assert err.value.extras[reason_args.CAUSE] == "orders.v1.ItemOutOfStock"


def test_a_failing_refusal_callback_is_a_bug():
    # A failing callback is a policy bug, dead-lettered by the coordinator
    # (C-0854): the router answers it coded, with the handler's cause.
    def failing(command_payload, refusal, ctx):
        raise Bug("STOCK_LEDGER_DOWN")

    policy = _reserving().on_refused(failing)
    with pytest.raises(CodedError) as err:
        policy.handle_refusal(_refused_command(4))
    assert err.value.extras[reason_args.CAUSE] == "STOCK_LEDGER_DOWN"


def test_the_router_routes_both_calls_to_the_policy():
    # The router hands each verb to its policy, and React's sources are the
    # aggregates of the events it names (input_aggregates).
    policy = _reserving()
    router = Router()
    router.register_policy(policy)
    assert policy.input_aggregates == ["order"]
    (answered,) = _reacted(router, _page(order_pb2.OrderPlaced(), 1))
    assert len(answered.outputs) == 1
    refusal = router.dispatch_handle_refusal(_refused_command(4))
    assert refusal.HasField("compensation")


def test_a_policy_is_made_with_its_name_alone():
    # It has no destination of its own, so code that still names one must fail
    # when it starts, not take the destination for a source.
    with pytest.raises(TypeError):
        PolicyDispatch("OrderFulfillment", "inventory")
