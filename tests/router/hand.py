"""Components written by hand: the router's dispatch tables over the
handler-contract fixture messages and ordinary handler functions, no
generated code (tests/router/test_hand_written.py hosts them,
tests/router/child_hand.py runs them as child processes)."""

from __future__ import annotations

from angzarr_client import ProcessManagerDeclares
from angzarr_client.router import (
    PolicyDispatch,
    ProcessManagerDispatch,
    ProjectorDispatch,
    Reaction,
    Rebuilder,
    command,
    fact,
)

from . import contract as fx
from .gen import counter_pb2, order_pb2

INCREASED = counter_pb2.Increased.DESCRIPTOR.full_name

# The destination stream the policy's commands are for.
BETA_ROOT = fx.uuid_of("beta-1")


def totals() -> ProjectorDispatch:
    def increased(view, _event, _ctx):
        view.count += 1

    return (
        ProjectorDispatch("totals", counter_pb2.CounterProjectorState)
        .for_aggregates("alpha", "beta")
        .on_event(INCREASED, increased)
        .finish(lambda view, _book: view)
    )


def reserving() -> PolicyDispatch:
    """Each Increased of "alpha" becomes a Reserve for "beta"; a refused
    Reserve becomes the fact StockUnavailable for the trigger's stream."""

    def refused(_command, _refusal, ctx):
        root = ctx.trigger.cover.root if ctx.trigger.cover is not None else None
        return [fact(root, order_pb2.StockUnavailable(item="x"))]

    return (
        PolicyDispatch("reserving", "beta")
        .on_event(
            "alpha",
            INCREASED,
            lambda _e, _c: [command(BETA_ROOT, counter_pb2.Reserve())],
        )
        .sending("test.counter.Reserve", "orders.v1.StockUnavailable")
        .on_refused(refused)
    )


def fulfilment() -> ProcessManagerDispatch:
    """Each OrderPlaced starts fulfilment: its own FulfillmentStarted and a
    ReserveStock for the inventory."""

    def started_one(state, _event):
        state.placed += 1

    def placed(_event, _state, _ctx):
        return Reaction(
            events=[order_pb2.FulfillmentStarted()],
            outputs=[
                command(fx.uuid_of("inv-7"), order_pb2.ReserveStock(item="apple"))
            ],
        )

    rebuilder = Rebuilder(order_pb2.FulfillmentState).apply(
        order_pb2.FulfillmentStarted.DESCRIPTOR.full_name, started_one
    )
    return ProcessManagerDispatch("fulfilment", "fulfilment", rebuilder).on_event(
        order_pb2.OrderPlaced.DESCRIPTOR.full_name, placed
    )


def fulfilment_declares() -> ProcessManagerDeclares:
    """What the fulfilment PM's descriptor declares beside its table."""
    return ProcessManagerDeclares(
        input_aggregates=["order"],
        starting_types=[order_pb2.OrderPlaced],
        sends=[order_pb2.ReserveStock],
    )
