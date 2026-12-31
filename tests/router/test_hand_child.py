"""A component written by hand (tests/router/hand.py's tables and a
descriptor from :func:`angzarr_client.describe`; no generated code)
launched as a child process and served to its parent.

Why it exists: a hand-written component of every kind must be launchable as
a child, as angzarr-embedded launches one. The parent waits for health
SERVING, calls ``ComponentService.Describe`` over the socket, then the
kind service. Judging the descriptor is the coordinator's job, never the
client's, so here the parent only reads it.
"""

from __future__ import annotations

import grpc
import pytest

from angzarr_client.proto.io.angzarr.component.v1 import (
    command_handler_pb2_grpc,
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
from .contract import TEST_PROGRAM_VERSION
from .gen import counter_pb2, order_pb2
from .test_child import Child

KINDS = ["aggregate", "policy", "process_manager", "projector"]


def _book(aggregate: str, event) -> types_pb2.EventBook:
    book = types_pb2.EventBook(cover=fx.cover_of(aggregate, f"{aggregate}-1"))
    book.pages.append(fx.event_page(0, pack(event)))
    return book


def _call_kind_service(kind: str, channel) -> None:
    """One delivery to the child's kind service, as the coordinator makes."""
    if kind == "aggregate":
        stub = command_handler_pb2_grpc.CommandHandlerServiceStub(channel)
        assert stub.Handle(fx.increase_command(1), timeout=10).accepted.events
    elif kind == "process_manager":
        stub = process_manager_pb2_grpc.ProcessManagerServiceStub(channel)
        request = process_manager_pb2.ProcessManagerRequest(
            events=_book("order", order_pb2.OrderPlaced())
        )
        assert stub.React(request, timeout=10).outputs
    elif kind == "policy":
        stub = policy_pb2_grpc.PolicyServiceStub(channel)
        request = policy_pb2.ReactRequest(
            events=_book("alpha", counter_pb2.Increased())
        )
        assert stub.React(request, timeout=10).outputs
    else:
        stub = projector_pb2_grpc.ProjectorServiceStub(channel)
        request = projector_pb2.ProjectRequest(
            events=_book("beta", counter_pb2.Increased())
        )
        assert stub.Project(request, timeout=10).HasField("projection")


@pytest.mark.parametrize("kind", KINDS)
def test_a_hand_written_child_is_described_and_served(kind, tmp_path):
    child = Child(str(tmp_path / "hand.sock"), kind, module="child_hand")
    try:
        with grpc.insecure_channel(child.address) as channel:
            stub = component_pb2_grpc.ComponentServiceStub(channel)
            descriptor = stub.Describe(component_pb2.DescribeRequest(), timeout=10)
            assert descriptor.WhichOneof("kind") == kind
            assert descriptor.rules_version == TEST_PROGRAM_VERSION
            _call_kind_service(kind, channel)
        code, rest, err = child.finish()
        assert code == 0, err
        assert rest == ""
    finally:
        child.kill()
