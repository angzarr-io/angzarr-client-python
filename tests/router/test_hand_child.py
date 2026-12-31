"""A component written by hand (tests/router/hand.py's tables and a
descriptor from :func:`angzarr.describe`; no generated code)
launched as a child process and served to its parent.

Why it exists: a hand-written component of every kind must be launchable as
a child, as angzarr-embedded launches one. The parent waits for its
readiness, calls ``ComponentService.Describe`` over the socket, then the
kind service. Judging the descriptor is the coordinator's job, never the
client's, so here the parent only reads it.
"""

from __future__ import annotations

import grpc
import pytest

from angzarr.proto.io.angzarr.component.v1 import (
    component_pb2,
    component_pb2_grpc,
    reactor_pb2,
    reactor_pb2_grpc,
)
from angzarr.proto.io.angzarr.v1 import types_pb2

from . import contract as fx
from .contract import TEST_PROGRAM_VERSION
from .gen import counter_pb2
from .test_child import Child

KINDS = ["aggregate", "policy", "projector", "reactor"]


def _increased(aggregate: str) -> tuple:
    pages = fx.event_pages(counter_pb2.Increased(), [0])
    return fx.cover_of(aggregate, f"{aggregate}-1"), pages


def _call_kind_service(kind: str, channel) -> None:
    """One delivery to the child's kind service, as the coordinator makes."""
    if kind == "aggregate":
        assert fx.send(channel, fx.increase_command(1)).accepted.events
    elif kind == "policy":
        (answer,) = fx.send(channel, fx.react_parts(*_increased("alpha")))
        assert answer.outputs
    elif kind == "reactor":
        cover, pages = _increased("alpha")
        trigger = reactor_pb2.ReactorTrigger(
            trigger=types_pb2.EventBook(cover=cover, pages=pages),
            key=fx.uuid_of("key"),
        )
        stub = reactor_pb2_grpc.ReactorServiceStub(channel)
        asked = reactor_pb2.VerdictRequest(trigger=trigger)
        assert stub.Verdict(iter([asked]), timeout=5).verdict
        assert stub.React(iter([trigger]), timeout=5).outputs
    else:
        (answer,) = fx.send(channel, fx.project_parts(*_increased("beta")))
        assert answer.publish


@pytest.mark.parametrize("kind", KINDS)
def test_a_hand_written_child_is_described_and_served(kind, tmp_path):
    child = Child(str(tmp_path / "hand.sock"), kind, module="child_hand")
    try:
        with grpc.insecure_channel(child.address) as channel:
            stub = component_pb2_grpc.ComponentServiceStub(channel)
            descriptor = stub.Describe(component_pb2.DescribeRequest(), timeout=10)
            assert descriptor.WhichOneof("kind") == kind
            assert descriptor.program_version == TEST_PROGRAM_VERSION
            _call_kind_service(kind, channel)
        code, rest, err = child.finish()
        assert code == 0, err
        assert rest == ""
    finally:
        child.kill()
