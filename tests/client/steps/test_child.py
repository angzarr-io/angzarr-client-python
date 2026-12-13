"""Step defs for parity/client/child.feature: the child-process launch
protocol (docs/design/child-protocol.md in angzarr-project, decisions 14.59
and 14.62 as amended by 14.80: no handshake line) against this package's
child shim, :func:`angzarr_client.child.run_child`.

The child is tests/client/child_order.py, launched as a host launches it:
stdin and stdout piped, stderr captured, the socket named in
``ANGZARR_SOCKET``. Readiness is health: a started child is one whose
overall server reports SERVING at the named socket. Its stdout is read
whole once it exits, so a step can tell whether anything was written there.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field

import grpc
import pytest
from google.protobuf import wrappers_pb2
from grpc_health.v1 import health_pb2, health_pb2_grpc
from pytest_bdd import given, parsers, scenarios, then, when

from angzarr_client.child import SOCKET_ENV
from angzarr_client.proto.io.angzarr.component.v1 import (
    command_handler_pb2,
    command_handler_pb2_grpc,
    component_pb2,
    component_pb2_grpc,
)
from angzarr_client.router import pack

from ..child_order import GATE_ENV

scenarios("parity/client/child.feature")

REPO = pathlib.Path(__file__).resolve().parents[3]
# How long a step waits for the child to do what it must; a deadline for a
# failing child, never a wait for an interleaving.
DEADLINE = 30.0
SOCKET_NAME = "child.sock"


@dataclass
class _World:
    tmp: pathlib.Path
    held: bool = False
    proc: subprocess.Popen | None = None
    # The path the parent names in ANGZARR_SOCKET; None leaves it unset.
    socket_path: str | None = None
    stdout: bytes = b""
    exit_code: int | None = None
    stderr: str = ""
    channels: list[grpc.Channel] = field(default_factory=list)

    @property
    def gate(self) -> pathlib.Path:
        return self.tmp / "gate"

    @property
    def sockets(self) -> pathlib.Path:
        """The directory the parent names its socket in: nothing else is
        written there, so whatever the child binds shows up in it."""
        return self.tmp / "sockets"

    def channel(self) -> grpc.Channel:
        ch = grpc.insecure_channel(f"unix:{self.socket_path}")
        self.channels.append(ch)
        return ch

    def finish(self) -> None:
        """Wait for the child to exit, keeping its exit code, its stdout and
        its stderr. A stdin the parent already closed is let go first:
        before Python 3.13, communicate() flushes it, and a closed file
        cannot be flushed."""
        if self.proc.stdin is not None and self.proc.stdin.closed:
            self.proc.stdin = None
        out, err = self.proc.communicate(timeout=DEADLINE)
        self.stdout += out
        self.exit_code = self.proc.returncode
        self.stderr = err.decode(errors="replace")


@pytest.fixture
def world():
    # A short directory: a Unix socket path holds at most 103 bytes, fewer
    # than pytest's own tmp_path may leave.
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cc-"))
    w = _World(tmp=tmp)
    w.sockets.mkdir()
    yield w
    for ch in w.channels:
        ch.close()
    if w.proc is not None and w.proc.poll() is None:
        w.proc.kill()
        w.proc.communicate()
    shutil.rmtree(tmp, ignore_errors=True)


def _launch(world: _World) -> None:
    env = dict(os.environ)
    env.pop(GATE_ENV, None)
    env.pop(SOCKET_ENV, None)
    if world.socket_path is not None:
        env[SOCKET_ENV] = world.socket_path
    if world.held:
        world.gate.mkdir()
        env[GATE_ENV] = str(world.gate)
    world.proc = subprocess.Popen(
        [sys.executable, "-m", "tests.client.child_order"],
        cwd=REPO,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if world.held:
        # The fixture's sync point (tests/client/child_order.py): the child
        # is bound and has found its health not yet SERVING.
        _until(world, lambda: (world.gate / "held").exists(), "looked at its health")


def _until(world: _World, done, what: str) -> None:
    """Wait until ``done()``, failing if the child exits or DEADLINE passes
    first."""
    end = time.monotonic() + DEADLINE
    while not done():
        if world.proc.poll() is not None or time.monotonic() > end:
            world.finish()
            pytest.fail(f"the child never {what}: {world.stderr}")
        time.sleep(0.01)


def _health(world: _World) -> int:
    stub = health_pb2_grpc.HealthStub(world.channel())
    return stub.Check(health_pb2.HealthCheckRequest(service=""), timeout=5).status


def _serving(world: _World) -> bool:
    if not os.path.exists(world.socket_path):
        return False
    try:
        return _health(world) == health_pb2.HealthCheckResponse.SERVING
    except grpc.RpcError:
        return False


# --- Given -----------------------------------------------------------------


@given(
    parsers.parse('a child serving an aggregate component for aggregate "{aggregate}"')
)
def _child(world: _World, aggregate: str) -> None:
    assert aggregate == "order"


@given(
    parsers.parse(
        'a child serving an aggregate component for aggregate "{aggregate}", '
        "its readiness held"
    )
)
def _child_held(world: _World, aggregate: str) -> None:
    assert aggregate == "order"
    world.held = True


@given("a parent that names a socket path in ANGZARR_SOCKET")
def _names_socket(world: _World) -> None:
    world.socket_path = str(world.sockets / SOCKET_NAME)


@given("a parent that names a socket path that is not UTF-8 in ANGZARR_SOCKET")
def _names_socket_not_utf8(world: _World) -> None:
    # The Latin-1 byte E9, held as the str the os module gives for it (its
    # surrogate escape), which Popen hands the child as the byte again.
    world.socket_path = os.fsdecode(os.fsencode(world.sockets) + b"/caf\xe9.sock")


@given("a parent that leaves ANGZARR_SOCKET unset")
def _leaves_socket_unset(world: _World) -> None:
    world.socket_path = None


@given(
    parsers.parse(
        'a started child serving an aggregate component for aggregate "{aggregate}"'
    )
)
def _started(world: _World, aggregate: str) -> None:
    assert aggregate == "order"
    world.socket_path = str(world.sockets / SOCKET_NAME)
    _launch(world)
    _until(world, lambda: _serving(world), "reported SERVING")


# --- When ------------------------------------------------------------------


@when("the parent launches the child")
def _launches(world: _World) -> None:
    _launch(world)


@when("the child's readiness is released")
def _release(world: _World) -> None:
    (world.gate / "release").touch()


@when(
    parsers.parse(
        'a HandleRequest for aggregate "{aggregate}" is sent to '
        "CommandHandlerService.Handle at its socket"
    )
)
def _handle(world: _World, aggregate: str) -> None:
    request = command_handler_pb2.HandleRequest()
    request.command.cover.aggregate = aggregate
    request.command.cover.root.value = bytes(16)
    request.command.page.payload.CopyFrom(pack(wrappers_pb2.StringValue(value="x")))
    stub = command_handler_pb2_grpc.CommandHandlerServiceStub(world.channel())
    response = stub.Handle(request, timeout=10)
    assert len(response.accepted.events) == 1


@when("the parent closes the child's stdin")
def _close_stdin(world: _World) -> None:
    world.proc.stdin.close()
    world.finish()


@when("the parent sends the child SIGTERM")
def _sigterm(world: _World) -> None:
    world.proc.send_signal(signal.SIGTERM)
    world.finish()


# --- Then ------------------------------------------------------------------


@then("ComponentService.Describe is served at that socket")
def _describe(world: _World) -> None:
    stub = component_pb2_grpc.ComponentServiceStub(world.channel())
    descriptor = stub.Describe(component_pb2.DescribeRequest(), timeout=10)
    assert descriptor.name == "order-component"
    assert descriptor.WhichOneof("kind") == "aggregate"
    assert descriptor.aggregate.aggregate == "order"


@then(
    parsers.re(
        r"the gRPC health service at that socket reports "
        r"(?P<status>SERVING|NOT_SERVING) for the overall server"
    )
)
def _health_is(world: _World, status: str) -> None:
    want = health_pb2.HealthCheckResponse.ServingStatus.Value(status)
    if want == health_pb2.HealthCheckResponse.SERVING:
        # The child turns SERVING on its own once ready: wait for it, with
        # the deadline a failing child is given.
        _until(world, lambda: _serving(world), "reported SERVING")
    assert _health(world) == want


@then("the child serves at no other path")
def _no_other_path(world: _World) -> None:
    # The only socket in the directory the parent named is the named one.
    assert sorted(p.name for p in world.sockets.iterdir()) == [SOCKET_NAME]


@then("the child shim has written nothing on the child's stdout")
def _stdout_empty(world: _World) -> None:
    assert world.exit_code == 0, world.stderr
    assert world.stdout == b""


@then("the child exits with a status other than 0")
def _exits_nonzero(world: _World) -> None:
    world.finish()
    assert world.exit_code not in (None, 0), world.stderr


@then(parsers.parse("the child exits with status {code:d}"))
def _exits(world: _World, code: int) -> None:
    assert world.exit_code == code, world.stderr


@then("the socket file at the path the parent named no longer exists")
def _socket_gone(world: _World) -> None:
    assert not os.path.exists(world.socket_path)


@then("nothing is served at that path")
def _nothing_at_path(world: _World) -> None:
    assert not os.path.exists(world.socket_path)
    assert list(world.sockets.iterdir()) == []
    assert "CHILD_SOCKET_NOT_UTF8" in world.stderr


@then("the child serves at no path")
def _serves_nowhere(world: _World) -> None:
    # It picks no path of its own: nothing is bound, and its start fails
    # for want of one.
    assert list(world.sockets.iterdir()) == []
    assert "CHILD_SOCKET_UNSET" in world.stderr
