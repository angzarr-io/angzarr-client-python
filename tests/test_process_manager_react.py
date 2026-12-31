"""A process manager's dispatch on ``ProcessManagerService`` (decision
14.118; angzarr-project docs/design/process-managers.md), against the Rust
router's behaviour (angzarr-router ``process_manager.rs``), the reference.

Why these tests exist: a process manager is an event handler with its own
state and stream, no longer an aggregate fed commands (decision 14.31,
retired). Its answer is its own events, each naming the handed event that
caused it (the coordinator stamps the event's EventCause from it), its
state with them folded in, and its outputs; each page reacts on the state
with the earlier pages' events folded in; and its one refusal callback sees
the state and answers as React does (the owner's ruling Q3).
"""

from __future__ import annotations

import pytest

from angzarr_client.proto.io.angzarr.component.v1 import (
    process_manager_pb2 as cpb,
)
from angzarr_client.proto.io.angzarr.v1 import reason_args, types_pb2
from angzarr_client.router import (
    CodedError,
    ProcessManagerDispatch,
    Reaction,
    Rebuilder,
    Router,
    command,
    pack,
)
from angzarr_client.router.errors import FOLD_FAILED_EMITTED, NO_REFUSAL_HANDLER
from tests.router.gen import order_pb2

INSTANCE = types_pb2.UUID(value=b"\x03" * 16)
INVENTORY = types_pb2.UUID(value=b"\x04" * 16)
CORRELATION = types_pb2.UUID(value=b"\x05" * 16)


def _page(message, sequence: int) -> types_pb2.EventPage:
    page = types_pb2.EventPage(
        event=pack(message), sequence=types_pb2.Sequence(sequence=sequence)
    )
    page.meta.correlation_id.CopyFrom(CORRELATION)
    return page


def _book(aggregate: str, *pages) -> types_pb2.EventBook:
    return types_pb2.EventBook(
        cover=types_pb2.Cover(aggregate=aggregate, root=INSTANCE), pages=pages
    )


def _history(*pages) -> types_pb2.EventBook:
    book = _book("fulfillment", *pages)
    book.next_sequence.sequence = len(pages)
    return book


def _delivered(state, event, ctx):
    state.delivered.append(order_pb2.ItemDelivered.FromString(event.value).item)


def _fulfillment(seen: list | None = None) -> ProcessManagerDispatch:
    """Starts fulfilment when an order is placed (its own event and a
    reservation), records each delivery as its own event, and answers a
    refused reservation with a hold request."""

    def placed(event, state, ctx):
        return Reaction(
            events=[order_pb2.FulfillmentStarted()],
            outputs=[command(INVENTORY, order_pb2.ReserveStock(item="apple"))],
        )

    def item_added(event, state, ctx):
        # What this page sees of the state: the deliveries already folded.
        if seen is not None:
            seen.append(list(state.delivered))
        item = order_pb2.ItemAdded.FromString(event.value).item
        return Reaction(events=[order_pb2.ItemDelivered(item=item)])

    def refused(command_payload, refusal, state, ctx):
        if seen is not None:
            seen.append((list(state.delivered), ctx.trigger.sequence.sequence))
        return Reaction(
            events=[order_pb2.ItemDelivered(item="held")],
            outputs=[command(INVENTORY, order_pb2.StockHoldRequested(item="apple"))],
        )

    rebuilder = Rebuilder(order_pb2.OrderState).apply_with_context(
        "orders.v1.ItemDelivered", _delivered
    )
    return (
        ProcessManagerDispatch("Fulfillment", "fulfillment", rebuilder)
        .on_event("orders.v1.OrderPlaced", placed)
        .on_event("orders.v1.ItemAdded", item_added)
        .on_refused(refused)
        .with_program_version("2.0.1")
    )


def _refused(trigger_sequence: int) -> cpb.ProcessManagerReactToRefusalRequest:
    sent = types_pb2.CommandBook(
        cover=types_pb2.Cover(aggregate="inventory", root=INVENTORY),
        page=types_pb2.CommandPage(payload=pack(order_pb2.ReserveStock(item="apple"))),
    )
    sent.page.produced.causation.sequence.sequence = trigger_sequence
    refused = types_pb2.RefusedCommand(
        trigger=_book("order", _page(order_pb2.OrderPlaced(), trigger_sequence)),
        command=sent,
        refusal=pack(order_pb2.ItemOutOfStock(item="apple")),
        instance=types_pb2.Cover(aggregate="fulfillment", root=INSTANCE),
    )
    return cpb.ProcessManagerReactToRefusalRequest(
        refused=refused,
        history=_history(_page(order_pb2.ItemDelivered(item="pear"), 0)),
    )


def test_react_answers_its_events_with_their_causes_its_state_and_its_outputs():
    response = _fulfillment().react(
        cpb.ProcessManagerRequest(
            events=_book("order", _page(order_pb2.OrderPlaced(), 3)),
            history=_history(),
        )
    )
    assert [e.event.type_url for e in response.events] == [
        "/orders.v1.FulfillmentStarted"
    ]
    assert [e.cause for e in response.events] == [types_pb2.Sequence(sequence=3)]
    assert [o.cause for o in response.outputs] == [types_pb2.Sequence(sequence=3)]
    assert response.outputs[0].WhichOneof("body") == "command"
    assert response.state.type_url == "/orders.v1.OrderState"
    assert response.rules_version == "2.0.1"


def test_each_page_reacts_on_the_state_with_the_earlier_pages_events_folded_in():
    # The history holds one delivery; the book two additions. The second
    # page sees the first page's own event already folded, and the answered
    # state holds all three.
    seen: list = []
    response = _fulfillment(seen).react(
        cpb.ProcessManagerRequest(
            events=_book(
                "order",
                _page(order_pb2.ItemAdded(item="a"), 7),
                _page(order_pb2.ItemAdded(item="b"), 8),
            ),
            history=_history(_page(order_pb2.ItemDelivered(item="pear"), 0)),
        )
    )
    assert seen == [["pear"], ["pear", "a"]]
    assert [e.cause.sequence for e in response.events] == [7, 8]
    state = order_pb2.OrderState.FromString(response.state.value)
    assert list(state.delivered) == ["pear", "a", "b"]


def test_an_undeclared_event_answers_nothing_but_the_state():
    response = _fulfillment().react(
        cpb.ProcessManagerRequest(
            events=_book("order", _page(order_pb2.OrderNoteAdded(note="x"), 1)),
            history=_history(_page(order_pb2.ItemDelivered(item="pear"), 0)),
        )
    )
    assert list(response.events) == [] and list(response.outputs) == []
    assert list(order_pb2.OrderState.FromString(response.state.value).delivered) == [
        "pear"
    ]


def test_react_to_refusal_sees_the_state_and_answers_as_react_does():
    # The owner's ruling Q3: the callback is handed the instance's state and
    # answers its events and outputs, each naming the trigger event.
    seen: list = []
    response = _fulfillment(seen).react_to_refusal(_refused(6))
    assert seen == [(["pear"], 6)]
    assert [e.cause.sequence for e in response.events] == [6]
    assert [o.cause.sequence for o in response.outputs] == [6]
    state = order_pb2.OrderState.FromString(response.state.value)
    assert list(state.delivered) == ["pear", "held"]


def test_react_to_refusal_without_a_callback_is_no_refusal_handler():
    bare = ProcessManagerDispatch(
        "Bare", "fulfillment", Rebuilder(order_pb2.OrderState)
    )
    with pytest.raises(CodedError) as err:
        bare.react_to_refusal(_refused(6))
    assert err.value.code == NO_REFUSAL_HANDLER
    assert err.value.extras == {reason_args.COMMAND_TYPE: "/orders.v1.ReserveStock"}


def test_an_answered_event_that_fails_to_fold_fails_the_book():
    # Its own events fold as they will be persisted; one its applier cannot
    # fold is a handler bug naming the emitted event.
    def rotten(state, event, ctx):
        raise ValueError("cannot fold")

    pm = _fulfillment()
    pm.rebuilder.apply_with_context("orders.v1.FulfillmentStarted", rotten)
    with pytest.raises(CodedError) as err:
        pm.react(
            cpb.ProcessManagerRequest(
                events=_book("order", _page(order_pb2.OrderPlaced(), 3)),
                history=_history(),
            )
        )
    assert err.value.code == FOLD_FAILED_EMITTED


def test_the_router_routes_the_process_managers_verbs_to_it():
    router = Router()
    router.register_process_manager(_fulfillment())
    answered = router.dispatch_pm_react(
        cpb.ProcessManagerRequest(
            events=_book("order", _page(order_pb2.OrderPlaced(), 3)),
            history=_history(),
        )
    )
    assert len(answered.events) == 1
    assert len(router.dispatch_pm_react_to_refusal(_refused(6)).outputs) == 1


def test_describe_takes_what_a_process_manager_reads_and_sends():
    # Its table, as Rust's, holds no input aggregates or sends: they are
    # its descriptor's, given to describe() (a hand-written descriptor) or
    # generated.
    from angzarr_client import ProcessManagerDeclares, describe

    pm = _fulfillment()
    descriptor = describe(
        pm,
        declares=ProcessManagerDeclares(
            input_aggregates=["order"],
            starting_types=[order_pb2.OrderPlaced],
            sends=[order_pb2.ReserveStock, "orders.v1.StockHoldRequested"],
        ),
    )
    assert descriptor.WhichOneof("kind") == "process_manager"
    described = descriptor.process_manager
    assert described.aggregate == "fulfillment"
    assert list(described.input_aggregates) == ["order"]
    assert list(described.sends) == [
        "orders.v1.ReserveStock",
        "orders.v1.StockHoldRequested",
    ]
    assert list(described.starting_types) == ["orders.v1.OrderPlaced"]
    assert describe(pm).process_manager.input_aggregates == []
