"""Step defs for features/client/aggregate_client.feature: how a command that
gets no answer reads to the caller of a real :class:`CommandHandlerClient`,
against the test backend (``_fakes.TestBackend``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import uuid4

import grpc
import pytest
from google.protobuf.timestamp_pb2 import Timestamp
from pytest_bdd import given, parsers, scenarios, then, when

from angzarr_client.client import CommandHandlerClient
from angzarr_client.errors import ClientError, GRPCError

from ._fakes import GenericCommand, TestBackend, order_type_url, route_endpoints

scenarios("features/client/aggregate_client.feature")


@dataclass
class _World:
    backend: TestBackend = field(default_factory=TestBackend)
    client: CommandHandlerClient | None = None
    failure: ClientError | None = None

    def send(self, timeout: float | None = None) -> None:
        command = (
            self.client.command("orders", uuid4())
            .with_id(uuid4())
            .with_command(order_type_url("AddItem"), GenericCommand(data="x"))
            .build()
        )
        with pytest.raises(ClientError) as failed:
            self.client.handle(command, timeout=timeout)
        self.failure = failed.value


@pytest.fixture
def state(monkeypatch) -> _World:
    world = _World()
    route_endpoints(monkeypatch, world.backend)
    return world


@given("a client connected to the test backend")
def _given_connected(state: _World) -> None:
    state.client = CommandHandlerClient.connect(state.backend.endpoint)


@given("the aggregate service is unavailable")
def _given_unavailable(state: _World) -> None:
    state.client = CommandHandlerClient.connect("unreachable.invalid:1310")


@given("the aggregate service does not respond in time")
def _given_slow(state: _World) -> None:
    state.backend.response_delay = 3.0


@when("I attempt to send a command")
def _when_attempt(state: _World) -> None:
    state.send()


@when("I send a command with a short timeout")
def _when_short_timeout(state: _World) -> None:
    state.send(timeout=0.2)


@then("the call fails because the service cannot be reached")
def _then_unreachable(state: _World) -> None:
    err = state.failure
    assert err.is_connection_error(), f"expected connection error, got {err!r}"


@then("the call fails because the deadline was exceeded")
def _then_deadline(state: _World) -> None:
    err = state.failure
    assert isinstance(err, GRPCError)
    assert err.grpc_code == grpc.StatusCode.DEADLINE_EXCEEDED


@then(parsers.parse("the failure is {status} with reason {reason} and arg {arg}"))
def _then_failure_keyed(state: _World, status: str, reason: str, arg: str) -> None:
    # Decision 14.156: the client's own timeout reads as a server's cut
    # does, keyed, its one arg the instant the caller's deadline fell
    # (RFC 3339 in UTC, a trailing Z).
    err = state.failure
    assert isinstance(err, GRPCError), err
    assert err.grpc_code == grpc.StatusCode[status]
    assert err.code == reason
    assert set(err.details) == {arg}
    fell = Timestamp()
    fell.FromJsonString(err.details[arg])
    assert err.details[arg].endswith("Z"), err.details[arg]
