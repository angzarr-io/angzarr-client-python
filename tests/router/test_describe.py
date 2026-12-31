"""``describe``: a hand-written component's ComponentDescriptor, built from
its dispatch table, so a component written without the code generator
needs no generated descriptor.

Why it exists: the coordinator pulls this descriptor and judges every
output, refusal and conflict mode against it (decision 14.42). A field
describe() drops or invents is a component the coordinator misjudges. Each
kind's arm, the options read from each message (conflict, refuses, emits,
``(root)``, commutes_with) and the defaults are pinned here. describe()
checks nothing: the coordinator does.
"""

from __future__ import annotations

import pytest
from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

from angzarr_client import ProcessManagerDeclares, describe
from angzarr_client.proto.io.angzarr.v1 import options_pb2, types_pb2
from angzarr_client.router import (
    AggregateDispatch,
    PolicyDispatch,
    ProcessManagerDispatch,
    ProjectorDispatch,
    Rebuilder,
)

from . import contract as fx
from .gen import counter_pb2, order_pb2

VERSION = "1.4.2+build.7"


# --- each kind -----------------------------------------------------------------


def test_an_aggregate_lists_its_commands_with_their_options_and_every_event():
    described = describe(fx.counter_aggregate([]), program_version=VERSION)
    assert described == types_pb2.ComponentDescriptor(
        name="counter",
        rules_version=VERSION,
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


def test_an_aggregates_facts_are_listed_and_their_emits_are_events():
    # The ledger records the fact Increased: a fact with no (fact) option
    # is described by name alone, and every event appears once.
    described = describe(fx.ledger_aggregate([], []), program_version=VERSION)
    assert [f.type_name for f in described.aggregate.facts] == [
        "test.counter.Increased"
    ]
    assert [e.type_name for e in described.aggregate.events] == [
        "test.counter.Increased"
    ]


def test_a_process_manager_takes_what_its_table_does_not_hold():
    described = describe(
        fx.fulfillment_pm("", sends=True),
        program_version=VERSION,
        declares=ProcessManagerDeclares(
            input_aggregates=["order"],
            starting_types=[
                order_pb2.OrderPlaced,
                "type.googleapis.com/orders.v1.ItemAdded",
                "example.com/types/v1/orders.v1.ItemDelivered",
            ],
            sends=[order_pb2.ReserveStock],
        ),
    )
    assert described == types_pb2.ComponentDescriptor(
        name="fulfillment",
        rules_version=VERSION,
        process_manager=types_pb2.ProcessManagerDescriptor(
            aggregate="fulfillment",
            state=types_pb2.StateDescriptor(type_name="orders.v1.FulfillmentState"),
            input_aggregates=["order"],
            # A type URL is cut to the name after its last slash.
            starting_types=[
                "orders.v1.OrderPlaced",
                "orders.v1.ItemAdded",
                "orders.v1.ItemDelivered",
            ],
            sends=["orders.v1.ReserveStock"],
            events=["orders.v1.FulfillmentStarted"],
        ),
    )


def test_a_policy_has_its_sources_its_one_destination_and_what_it_sends():
    policy = (
        PolicyDispatch("order-fulfillment", "inventory")
        .on_event("order", "orders.v1.OrderPlaced", lambda _e, _c: [])
        .on_event("order", "orders.v1.ItemAdded", lambda _e, _c: [])
        .on_event("payment", "orders.v1.PriceMoved", lambda _e, _c: [])
        .sending("orders.v1.ReserveStock", "orders.v1.StockHoldRequested")
    )
    assert describe(policy, program_version=VERSION) == types_pb2.ComponentDescriptor(
        name="order-fulfillment",
        rules_version=VERSION,
        policy=types_pb2.PolicyDescriptor(
            # Each source once, in the order first named.
            input_aggregates=["order", "payment"],
            output_aggregate="inventory",
            sends=["orders.v1.ReserveStock", "orders.v1.StockHoldRequested"],
        ),
    )


def test_a_projector_has_each_aggregate_it_reads():
    projector = fx.counter_projector("counter", "ledger", "order")
    assert describe(projector, program_version=VERSION) == (
        types_pb2.ComponentDescriptor(
            name="counter-projector",
            rules_version=VERSION,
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
    assert describe(table).rules_version == "9.9.9"
    assert describe(table, program_version=VERSION).rules_version == VERSION


def test_the_state_type_may_be_named_by_class_or_by_full_name():
    table = fx.counter_aggregate([])
    by_class = describe(table, state_type=order_pb2.OrderState)
    by_name = describe(table, state_type="orders.v1.OrderState")
    assert by_class.aggregate.state.type_name == "orders.v1.OrderState"
    assert by_name.aggregate.state == by_class.aggregate.state


def test_a_process_manager_declares_nothing_by_default():
    described = describe(
        ProcessManagerDispatch("bare", "bare", Rebuilder(counter_pb2.CounterState))
    ).process_manager
    assert list(described.input_aggregates) == []
    assert list(described.starting_types) == []
    assert list(described.sends) == []


# --- options read from each message's descriptor ---------------------------------


def _runtime_messages():
    """Messages whose protos set the options the fixtures do not: a command
    with a conflict mode and a ``(root)`` UUID field, a fact with a
    ``(root)`` string field, and an event that commutes with another. Built
    at run time in the default pool."""
    name = "test/describe/options.proto"
    pool = descriptor_pool.Default()
    try:
        pool.FindFileByName(name)
    except KeyError:
        file = descriptor_pb2.FileDescriptorProto(
            name=name,
            package="test.describe",
            syntax="proto3",
            dependency=["io/angzarr/v1/options.proto", "io/angzarr/v1/types.proto"],
        )
        place = file.message_type.add(name="Place")
        option = place.options.Extensions[options_pb2.command]
        option.conflict = options_pb2.CONFLICT_MODE_COMMUTATIVE
        option.emits.append("test.describe.Placed")
        root = place.field.add(
            name="order",
            number=3,
            type=descriptor_pb2.FieldDescriptorProto.TYPE_MESSAGE,
            type_name=".io.angzarr.v1.UUID",
            label=descriptor_pb2.FieldDescriptorProto.LABEL_OPTIONAL,
        )
        root.options.Extensions[options_pb2.root] = True
        arrived = file.message_type.add(name="Arrived")
        arrived.options.Extensions[options_pb2.fact].emits.append(
            "test.describe.Placed"
        )
        key = arrived.field.add(
            name="key",
            number=2,
            type=descriptor_pb2.FieldDescriptorProto.TYPE_STRING,
            label=descriptor_pb2.FieldDescriptorProto.LABEL_OPTIONAL,
        )
        key.options.Extensions[options_pb2.root] = True
        placed = file.message_type.add(name="Placed")
        placed.options.Extensions[options_pb2.commutes_with].append(
            "test.describe.Placed"
        )
        pool.Add(file)
    return {
        n: message_factory.GetMessageClass(
            pool.FindMessageTypeByName(f"test.describe.{n}")
        )
        for n in ("Place", "Arrived", "Placed")
    }


def test_a_messages_options_are_described_as_its_proto_declares_them():
    _runtime_messages()
    table = (
        AggregateDispatch("placing", "placing", Rebuilder(counter_pb2.CounterState))
        .on_command("test.describe.Place", lambda _c, _s, _x: [])
        .on_fact("test.describe.Arrived", lambda _f, _s, _x: [])
    )
    described = describe(table, program_version=VERSION).aggregate
    assert list(described.commands) == [
        types_pb2.CommandDescriptor(
            type_name="test.describe.Place",
            conflict=options_pb2.CONFLICT_MODE_COMMUTATIVE,
            emits=["test.describe.Placed"],
            root=types_pb2.RootField(number=3, kind=types_pb2.ROOT_KIND_UUID),
        )
    ]
    assert list(described.facts) == [
        types_pb2.FactDescriptor(
            type_name="test.describe.Arrived",
            emits=["test.describe.Placed"],
            root=types_pb2.RootField(number=2, kind=types_pb2.ROOT_KIND_NATURAL_KEY),
        )
    ]
    # An emitted event is described once, with what it commutes with.
    assert list(described.events) == [
        types_pb2.EventDescriptor(
            type_name="test.describe.Placed", commutes_with=["test.describe.Placed"]
        )
    ]


def test_a_type_not_in_the_pool_is_described_by_name_alone():
    table = AggregateDispatch(
        "ghost", "ghost", Rebuilder(counter_pb2.CounterState)
    ).on_command("test.describe.Unimported", lambda _c, _s, _x: [])
    assert list(describe(table).aggregate.commands) == [
        types_pb2.CommandDescriptor(type_name="test.describe.Unimported")
    ]


def test_describe_checks_nothing():
    # The coordinator judges a descriptor (decision 14.42): a policy with no
    # destination, a projector reading no aggregate and a missing rules
    # version are all described as they are.
    assert describe(PolicyDispatch("lone", "")).policy.output_aggregate == ""
    assert describe(ProjectorDispatch("all", lambda: None)).projector == (
        types_pb2.ProjectorDescriptor()
    )
    assert describe(fx.counter_aggregate([])).rules_version == ""
