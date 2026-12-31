"""``describe``: a hand-written component's ComponentDescriptor, built from
its dispatch table, so a component written without the code generator
needs no generated descriptor.

Why it exists: the coordinator pulls this descriptor and judges every
output, refusal and conflict mode against it (decision 14.42). A field
describe() drops or invents is a component the coordinator misjudges. Each
kind's arm, what each message declares (its conflict mode, what it refuses and
emits, what an event commutes with) and the defaults are pinned here. describe()
checks nothing: the coordinator does.
"""

from __future__ import annotations

import pytest

from angzarr_client import describe
from angzarr_client.proto.io.angzarr.v1 import options_pb2, types_pb2
from angzarr_client.router import (
    AggregateDispatch,
    PolicyDispatch,
    ProjectorDispatch,
    Rebuilder,
)

from .. import marked
from . import contract as fx
from .gen import counter_pb2, order_pb2

VERSION = "1.4.2+build.7"


# --- each kind -----------------------------------------------------------------


def test_an_aggregate_lists_its_commands_with_their_options_and_every_event():
    described = describe(fx.counter_aggregate([]), program_version=VERSION)
    assert described == types_pb2.ComponentDescriptor(
        name="counter",
        program_version=VERSION,
        aggregate=types_pb2.AggregateDescriptor(
            aggregate="counter",
            state=types_pb2.StateDescriptor(type_name="test.counter.CounterState"),
            commands=[
                types_pb2.CommandDescriptor(type_name="test.counter.FailHard"),
                types_pb2.CommandDescriptor(
                    type_name="test.counter.IncreaseBy",
                    refuses=["test.counter.ValueNotPositive"],
                    emits=["test.counter.Increased"],
                ),
            ],
            events=[types_pb2.EventDescriptor(type_name="test.counter.Increased")],
        ),
    )


def test_a_policy_has_its_sources_and_what_it_sends():
    policy = (
        PolicyDispatch("order-fulfillment")
        .on_event("order", "orders.v1.OrderPlaced", lambda _e, _c: [])
        .on_event("order", "orders.v1.ItemAdded", lambda _e, _c: [])
        .on_event("payment", "orders.v1.PriceMoved", lambda _e, _c: [])
        .sending(
            "orders.v1.ReserveStock",
            "orders.v1.RecordStockHoldRequest",
            "shop.v1.RecordClosing",
        )
    )
    assert describe(policy, program_version=VERSION) == types_pb2.ComponentDescriptor(
        name="order-fulfillment",
        program_version=VERSION,
        policy=types_pb2.PolicyDescriptor(
            # Each source once, in the order first named.
            input_aggregates=["order", "payment"],
            sends=[
                "orders.v1.ReserveStock",
                "orders.v1.RecordStockHoldRequest",
                "shop.v1.RecordClosing",
            ],
            # The one that any aggregate may take: the coordinator cannot tell
            # whose it is from its type.
            shared_facts=["shop.v1.RecordClosing"],
        ),
    )


def test_a_projector_has_each_aggregate_it_reads():
    projector = fx.counter_projector("counter", "ledger", "order")
    assert describe(projector, program_version=VERSION) == (
        types_pb2.ComponentDescriptor(
            name="counter-projector",
            program_version=VERSION,
            projector=types_pb2.ProjectorDescriptor(
                input_aggregates=["counter", "ledger", "order"]
            ),
        )
    )


def test_a_table_of_no_known_kind_is_not_described():
    with pytest.raises(TypeError, match="not a component's dispatch table"):
        describe(object(), program_version=VERSION)


# --- the defaults ---------------------------------------------------------------


def test_the_program_version_defaults_to_the_tables_own():
    table = fx.counter_aggregate([]).with_program_version("9.9.9")
    assert describe(table).program_version == "9.9.9"
    assert describe(table, program_version=VERSION).program_version == VERSION


def test_the_state_type_may_be_named_by_class_or_by_full_name():
    table = fx.counter_aggregate([])
    by_class = describe(table, state_type=order_pb2.OrderState)
    by_name = describe(table, state_type="orders.v1.OrderState")
    assert by_class.aggregate.state.type_name == "orders.v1.OrderState"
    assert by_name.aggregate.state == by_class.aggregate.state


def test_an_aggregate_that_declares_no_state_has_none():
    table = AggregateDispatch("bare", "bare", Rebuilder())
    assert not describe(table).aggregate.HasField("state")


# --- what each message's proto declares -----------------------------------------


def _shop() -> AggregateDispatch:
    handler = lambda _input, _state, _ctx: []
    return (
        AggregateDispatch("shop", "shop", Rebuilder())
        .on_command("shop.v1.AddItem", handler)
        .on_fact("shop.v1.RecordPriceSeen", handler)
        .on_fact("shop.v1.RecordClosing", handler)
    )


def test_a_message_is_described_as_its_proto_declares_it():
    described = describe(_shop(), declared_by=marked.Shop).aggregate
    assert list(described.commands) == [
        types_pb2.CommandDescriptor(
            type_name="shop.v1.AddItem",
            conflict=options_pb2.CONFLICT_MODE_COMMUTATIVE,
            emits=["shop.v1.ItemAdded"],
        )
    ]
    assert list(described.facts) == [
        # A shared fact emits what the aggregate's declaration says.
        types_pb2.FactDescriptor(
            type_name="shop.v1.RecordClosing", emits=["shop.v1.ItemAdded"]
        ),
        types_pb2.FactDescriptor(
            type_name="shop.v1.RecordPriceSeen", emits=["shop.v1.PriceSeen"]
        ),
    ]


def test_an_event_is_described_once_and_commuting_stands_on_both():
    # The coordinator looks at either event of a pair, though one declares it.
    assert list(describe(_shop()).aggregate.events) == [
        types_pb2.EventDescriptor(
            type_name="shop.v1.ItemAdded", commutes_with=["shop.v1.PriceSeen"]
        ),
        types_pb2.EventDescriptor(
            type_name="shop.v1.PriceSeen", commutes_with=["shop.v1.ItemAdded"]
        ),
    ]


def test_a_shared_fact_emits_nothing_known_without_the_declaration():
    closing, _seen = describe(_shop()).aggregate.facts
    assert closing == types_pb2.FactDescriptor(type_name="shop.v1.RecordClosing")


def test_a_type_not_in_the_pool_is_described_by_name_alone():
    table = AggregateDispatch(
        "ghost", "ghost", Rebuilder(counter_pb2.CounterState)
    ).on_command("test.describe.Unimported", lambda _c, _s, _x: [])
    assert list(describe(table).aggregate.commands) == [
        types_pb2.CommandDescriptor(type_name="test.describe.Unimported")
    ]


def test_describe_checks_nothing():
    # The coordinator judges a descriptor (decision 14.42): a policy that sends
    # nothing, a projector reading no aggregate and a missing program version
    # are all described as they are.
    assert describe(PolicyDispatch("lone")).policy == types_pb2.PolicyDescriptor()
    assert describe(ProjectorDispatch("all", lambda: None)).projector == (
        types_pb2.ProjectorDescriptor()
    )
    assert describe(fx.counter_aggregate([])).program_version == ""
