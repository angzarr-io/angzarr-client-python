"""Components written by hand: the router's dispatch tables over the
handler-contract fixture messages and ordinary handler functions, no
generated code (tests/router/test_hand_written.py hosts them,
tests/router/child_hand.py runs them as child processes)."""

from __future__ import annotations

from angzarr.router import (
    Deliver,
    PolicyDispatch,
    ProjectorDispatch,
    ReactorDispatch,
    command,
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
        ProjectorDispatch("totals", counter_pb2.CounterState)
        .for_aggregates("alpha", "beta")
        .on_event(INCREASED, increased)
        .finish(lambda view, _book: view)
    )


def reserving() -> PolicyDispatch:
    """Each Increased of "alpha" becomes a Reserve for "beta"; a refused
    Reserve becomes the fact RecordStockUnavailable for the stream that led to
    it."""

    def refused(_command, _refusal, _ctx):
        return order_pb2.RecordStockUnavailable(item="x")

    return (
        PolicyDispatch("reserving")
        .on_event(
            "alpha",
            INCREASED,
            lambda _e, _c: [command(BETA_ROOT, counter_pb2.Reserve())],
        )
        .sending("test.counter.Reserve", "orders.v1.RecordStockUnavailable")
        .on_refused(refused)
    )


def booking() -> ReactorDispatch:
    """Each Increased of "alpha" is acted on, and reported as a Reserve."""
    return (
        ReactorDispatch("booking")
        .on_event(
            "alpha",
            INCREASED,
            lambda _e, _c: [command(BETA_ROOT, counter_pb2.Reserve())],
            lambda _e, _c: Deliver(),
        )
        .sending("test.counter.Reserve")
    )
