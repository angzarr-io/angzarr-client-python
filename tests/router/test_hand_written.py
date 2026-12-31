"""A projector, a policy and a process manager written by hand: no
generated code, only the router's dispatch tables, ordinary handler
functions and :func:`angzarr_client.describe`, each hosted by a
ComponentHost and called over gRPC as its coordinator would.

Why it exists: a component written without the code generator must be as
servable as a generated one. Its descriptor comes from describe(), and its
kind service answers the coordinator's calls. Handlers are synchronous: the
router calls them directly and the host runs dispatch on its worker pool.
"""

from __future__ import annotations

import pytest

from angzarr_client import ComponentHost, describe
from angzarr_client.proto.io.angzarr.component.v1 import (
    component_pb2,
    component_pb2_grpc,
    policy_pb2,
    policy_pb2_grpc,
    process_manager_pb2,
    process_manager_pb2_grpc,
    projector_pb2,
    projector_pb2_grpc,
)
from angzarr_client.proto.io.angzarr.v1 import types_pb2
from angzarr_client.router import pack

from . import contract as fx
from .gen import counter_pb2, order_pb2
from .hand import BETA_ROOT, fulfilment, fulfilment_declares, reserving, totals
from .test_host import started  # noqa: F401 - the fixture

VERSION = "2.0.0+hand"


def _book(aggregate: str, *events, first: int = 0) -> types_pb2.EventBook:
    book = types_pb2.EventBook(cover=fx.cover_of(aggregate, f"{aggregate}-1"))
    for offset, event in enumerate(events):
        book.pages.append(fx.event_page(first + offset, pack(event)))
    return book


def _describe_call(channel) -> types_pb2.ComponentDescriptor:
    stub = component_pb2_grpc.ComponentServiceStub(channel)
    return stub.Describe(component_pb2.DescribeRequest(), timeout=5)


# --- a projector over several source aggregates ----------------------------------


@pytest.fixture
def projector_channel(started):  # noqa: F811
    table = totals()
    host = ComponentHost(program_version=VERSION)
    host.add_projector(table, describe(table, program_version=VERSION))
    return started(host)


def test_a_hand_written_projector_describes_each_source(projector_channel):
    assert _describe_call(projector_channel) == types_pb2.ComponentDescriptor(
        name="totals",
        rules_version=VERSION,
        projector=types_pb2.ProjectorDescriptor(input_aggregates=["alpha", "beta"]),
    )


@pytest.mark.parametrize("aggregate", ["alpha", "beta"])
def test_a_hand_written_projector_folds_a_run_of_each_source(
    projector_channel, aggregate
):
    stub = projector_pb2_grpc.ProjectorServiceStub(projector_channel)
    run = _book(aggregate, counter_pb2.Increased(), counter_pb2.Increased(), first=4)
    answer = stub.Project(projector_pb2.ProjectRequest(events=run), timeout=5)
    view = counter_pb2.CounterProjectorState.FromString(answer.projection.value)
    assert view.count == 2


def test_a_hand_written_projector_folds_nothing_of_another_aggregate(
    projector_channel,
):
    stub = projector_pb2_grpc.ProjectorServiceStub(projector_channel)
    run = _book("gamma", counter_pb2.Increased())
    answer = stub.Project(projector_pb2.ProjectRequest(events=run), timeout=5)
    view = counter_pb2.CounterProjectorState.FromString(answer.projection.value)
    assert view.count == 0


# --- a policy ------------------------------------------------------------------


@pytest.fixture
def policy_channel(started):  # noqa: F811
    table = reserving()
    host = ComponentHost(program_version=VERSION)
    host.add_policy(table, describe(table, program_version=VERSION))
    return started(host)


def test_a_hand_written_policy_describes_its_sources_and_destination(policy_channel):
    assert _describe_call(policy_channel) == types_pb2.ComponentDescriptor(
        name="reserving",
        rules_version=VERSION,
        policy=types_pb2.PolicyDescriptor(
            input_aggregates=["alpha"],
            output_aggregate="beta",
            sends=["test.counter.Reserve", "orders.v1.StockUnavailable"],
        ),
    )


def test_a_hand_written_policy_answers_its_outputs_by_cause(policy_channel):
    stub = policy_pb2_grpc.PolicyServiceStub(policy_channel)
    book = _book("alpha", counter_pb2.Increased(), counter_pb2.Increased(), first=7)
    answer = stub.React(policy_pb2.ReactRequest(events=book), timeout=5)
    assert [o.cause.sequence for o in answer.outputs] == [7, 8]
    assert [o.root for o in answer.outputs] == [BETA_ROOT, BETA_ROOT]


def test_a_hand_written_policy_answers_a_refusal_with_outputs(policy_channel):
    stub = policy_pb2_grpc.PolicyServiceStub(policy_channel)
    refused = types_pb2.RefusedCommand(
        trigger=_book("alpha", counter_pb2.Increased(), first=7)
    )
    refused.command.page.payload.CopyFrom(pack(counter_pb2.Reserve()))
    answer = stub.ReactToRefusal(refused, timeout=5)
    assert [o.WhichOneof("body") for o in answer.outputs] == ["fact"]
    fact = answer.outputs[0].fact
    assert fact.type_url == "/orders.v1.StockUnavailable"
    assert order_pb2.StockUnavailable.FromString(fact.value).item == "x"
    assert answer.outputs[0].cause.sequence == 7


# --- a process manager ---------------------------------------------------------


@pytest.fixture
def pm_channel(started):  # noqa: F811
    table = fulfilment()
    host = ComponentHost(program_version=VERSION)
    host.add_process_manager(
        table,
        describe(table, program_version=VERSION, declares=fulfilment_declares()),
    )
    return started(host)


def test_a_hand_written_process_manager_describes_its_state_and_starts(pm_channel):
    assert _describe_call(pm_channel) == types_pb2.ComponentDescriptor(
        name="fulfilment",
        rules_version=VERSION,
        process_manager=types_pb2.ProcessManagerDescriptor(
            aggregate="fulfilment",
            state=types_pb2.StateDescriptor(type_name="orders.v1.FulfillmentState"),
            input_aggregates=["order"],
            starting_types=["orders.v1.OrderPlaced"],
            sends=["orders.v1.ReserveStock"],
            events=["orders.v1.FulfillmentStarted"],
        ),
    )


def test_a_hand_written_process_manager_reacts_with_its_events_and_outputs(
    pm_channel,
):
    stub = process_manager_pb2_grpc.ProcessManagerServiceStub(pm_channel)
    request = process_manager_pb2.ProcessManagerRequest(
        events=_book("order", order_pb2.OrderPlaced(), first=2),
        history=types_pb2.EventBook(cover=fx.cover_of("fulfilment", "order-1")),
    )
    answer = stub.React(request, timeout=5)
    assert [fx.type_name(e.event) for e in answer.events] == [
        "orders.v1.FulfillmentStarted"
    ]
    assert [o.cause.sequence for o in answer.outputs] == [2]
    assert answer.rules_version == VERSION
    state = order_pb2.FulfillmentState.FromString(answer.state.value)
    assert state.placed == 1
