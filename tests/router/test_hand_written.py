"""A projector and a policy written by hand: no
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
)
from angzarr_client.proto.io.angzarr.v1 import types_pb2
from angzarr_client.router import pack

from . import contract as fx
from .gen import counter_pb2, order_pb2
from .hand import BETA_ROOT, reserving, totals
from .test_host import started  # noqa: F401 - the fixture

VERSION = "2.0.0+hand"


def _increased(aggregate: str, *sequences: int) -> tuple:
    pages = fx.event_pages(counter_pb2.Increased(), sequences)
    return fx.cover_of(aggregate, f"{aggregate}-1"), pages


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
        program_version=VERSION,
        projector=types_pb2.ProjectorDescriptor(input_aggregates=["alpha", "beta"]),
    )


@pytest.mark.parametrize(
    ("aggregate", "counts"), [("alpha", [1, 1]), ("beta", [1, 1]), ("gamma", [0, 0])]
)
def test_a_hand_written_projector_folds_the_events_of_each_source_alone(
    projector_channel, aggregate, counts
):
    parts = fx.project_parts(*_increased(aggregate, 4, 5))
    answers = fx.send(projector_channel, parts)
    assert [a.sequence.sequence for a in answers] == [4, 5]
    assert [fx.projected_count(a) for a in answers] == counts


# --- a policy ------------------------------------------------------------------


@pytest.fixture
def policy_channel(started):  # noqa: F811
    table = reserving()
    host = ComponentHost(program_version=VERSION)
    host.add_policy(table, describe(table, program_version=VERSION))
    return started(host)


def test_a_hand_written_policy_describes_its_sources_and_what_it_sends(policy_channel):
    assert _describe_call(policy_channel) == types_pb2.ComponentDescriptor(
        name="reserving",
        program_version=VERSION,
        policy=types_pb2.PolicyDescriptor(
            input_aggregates=["alpha"],
            sends=["test.counter.Reserve", "orders.v1.RecordStockUnavailable"],
        ),
    )


def test_a_hand_written_policy_answers_its_outputs_by_cause(policy_channel):
    answers = fx.send(policy_channel, fx.react_parts(*_increased("alpha", 7, 8)))
    outputs = [output for answer in answers for output in answer.outputs]
    assert [o.cause.sequence for o in outputs] == [7, 8]
    assert [o.cover.root for o in outputs] == [BETA_ROOT, BETA_ROOT]


def test_a_hand_written_policy_answers_a_refusal_with_a_fact(policy_channel):
    cover, pages = _increased("alpha", 7)
    refused = types_pb2.RefusedCommand(
        trigger=types_pb2.EventBook(cover=cover, pages=pages)
    )
    refused.command.page.payload.CopyFrom(pack(counter_pb2.Reserve()))
    answer = fx.send(policy_channel, [refused])
    assert answer.compensation == pack(order_pb2.RecordStockUnavailable(item="x"))
