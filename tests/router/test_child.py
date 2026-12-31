"""The child-process contract (angzarr.child) with the
handler-contract tier's counter: a parent launches tests/router/child_counter.py
as a child, waits for its readiness to report SERVING at the socket it
named, and calls ComponentService.Describe and
CommandHandlerService.Handle there.

Why it exists: parity/client/child.feature (tests/client/steps/test_child.py)
binds the launch contract with a minimal component. These tests prove a
real handler-contract component is served the same way, and pin what the
feature leaves to the binding: a relative socket path is made absolute
against the child's working directory, and a child that cannot bind exits
non-zero with nothing on stdout.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import grpc
import pytest
from grpc_health.v1 import health_pb2, health_pb2_grpc

from angzarr.child import SOCKET_ENV
from angzarr.proto.io.angzarr.component.v1 import (
    component_pb2,
    component_pb2_grpc,
)

from . import contract as fx
from .contract import TEST_PROGRAM_VERSION

REPO = Path(__file__).resolve().parents[2]
STARTUP_TIMEOUT = 30


class Child:
    """A child fixture (``module`` under tests/router, given ``argv``; the
    counter by default) launched as a parent launches it: stdin and stdout
    piped, the socket path in the environment. Ready once
    ``angzarr-readiness`` reports SERVING at that socket: a host asks for that
    name, and a child that does not know it is refused."""

    def __init__(
        self, socket_path: str, *argv: str, module: str = "child_counter"
    ) -> None:
        env = dict(os.environ)
        env[SOCKET_ENV] = socket_path
        self.proc = subprocess.Popen(
            [sys.executable, "-m", f"tests.router.{module}", *argv],
            cwd=REPO,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.path = os.path.join(REPO, socket_path)
        self.address = f"unix:{self.path}"
        self._wait_serving()

    def _wait_serving(self) -> None:
        deadline = time.monotonic() + STARTUP_TIMEOUT
        with grpc.insecure_channel(self.address) as channel:
            stub = health_pb2_grpc.HealthStub(channel)
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    _, err = self.proc.communicate(timeout=10)
                    pytest.fail(f"child exited before serving: {err.decode()}")
                try:
                    asked = health_pb2.HealthCheckRequest(service="angzarr-readiness")
                    status = stub.Check(asked, timeout=1)
                    if status.status == health_pb2.HealthCheckResponse.SERVING:
                        return
                except grpc.RpcError:
                    pass
                time.sleep(0.05)
        self.kill()
        pytest.fail(f"child not SERVING within {STARTUP_TIMEOUT}s")

    def finish(self, how: str = "stdin") -> tuple[int, str, str]:
        """End the child (closing stdin, or by SIGTERM or SIGINT) and return its exit
        code, its stdout and its stderr."""
        if how != "stdin":
            self.proc.send_signal(signal.Signals[how.upper()])
        out, err = self.proc.communicate(timeout=30)
        return self.proc.returncode, out.decode(), err.decode()

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.communicate()


@pytest.fixture
def child(tmp_path):
    c = Child(str(tmp_path / "child.sock"))
    yield c
    c.kill()


def test_the_child_serves_describe_over_the_socket(child):
    with grpc.insecure_channel(child.address) as channel:
        stub = component_pb2_grpc.ComponentServiceStub(channel)
        descriptor = stub.Describe(component_pb2.DescribeRequest(), timeout=10)
    assert descriptor.name == "counter"
    assert descriptor.WhichOneof("kind") == "aggregate"
    assert descriptor.program_version == TEST_PROGRAM_VERSION


def test_the_child_serves_handle_over_the_socket(child):
    with grpc.insecure_channel(child.address) as channel:
        answer = fx.send(channel, fx.increase_command(2))
    assert [fx.type_name(e) for e in answer.accepted.events] == [
        "test.counter.Increased",
        "test.counter.Increased",
    ]
    assert answer.program_version == TEST_PROGRAM_VERSION


@pytest.mark.parametrize("how", ["stdin", "sigterm"])
def test_a_stopped_child_exits_cleanly_with_nothing_on_stdout(child, how):
    code, out, err = child.finish(how)
    assert code == 0, err
    assert out == ""
    assert not os.path.exists(child.path)


@pytest.mark.parametrize(
    ("runs", "how"), [("child", "stdin"), ("child", "sigterm"), ("run", "sigterm")]
)
def test_a_handler_that_never_returns_does_not_keep_the_process(tmp_path, runs, how):
    # Python joins a pool's threads as it exits, so one stuck handler would
    # hold the process until its host kills it, socket and buffered log left
    # behind (child-protocol.md section 5).
    entered = tmp_path / "entered"
    argv = (runs, str(entered), "0.2")
    c = Child(str(tmp_path / "stuck.sock"), *argv, module="child_stuck")
    try:
        with grpc.insecure_channel(c.address) as channel:
            parts = fx.delivery("counter", 1)
            call = fx.rpc(channel, parts)(iter(parts), timeout=60)
            deadline = time.monotonic() + STARTUP_TIMEOUT
            while not entered.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert entered.exists()
            code, out, err = c.finish(how)
            with pytest.raises(grpc.RpcError) as cut:
                list(call)
        assert cut.value.code() == grpc.StatusCode.UNAVAILABLE
    finally:
        c.kill()
    assert code == 0, err
    assert not os.path.exists(c.path)
    printed = err if runs == "child" else out
    assert "printed by the handler" in printed
    assert "logged by the handler" in err


@pytest.mark.parametrize("held", ["full", "crash"])
@pytest.mark.parametrize("runs", ["child", "run"])
def test_output_that_nobody_reads_does_not_keep_the_process(tmp_path, runs, held):
    # What is still to be written goes to a full pipe, the line that says that
    # the handler crashed too: waited for, it holds the process as a handler
    # that never returns does.
    entered = tmp_path / "entered"
    argv = (runs, str(entered), "0.2", held)
    c = Child(str(tmp_path / "full.sock"), *argv, module="child_stuck")
    try:
        with grpc.insecure_channel(c.address) as channel:
            parts = fx.delivery("counter", 1)
            call = fx.rpc(channel, parts)(iter(parts), timeout=60)
            deadline = time.monotonic() + STARTUP_TIMEOUT
            while not entered.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert entered.exists()
            c.proc.send_signal(signal.SIGTERM)
            assert c.proc.wait(timeout=20) == 0
            call.cancel()
    finally:
        c.kill()
    assert not os.path.exists(c.path)


@pytest.mark.parametrize(
    ("runs", "held", "how"),
    [
        ("child", "early", "sigterm"),
        ("child", "early", "stdin"),
        ("run", "early", "sigterm"),
        ("child", "main", "sigterm"),
        ("child", "main", "stdin"),
        ("run", "main", "sigterm"),
    ],
)
def test_a_main_thread_that_is_held_does_not_keep_the_process(
    tmp_path, runs, held, how
):
    # It writes that the host started, to a pipe that nobody reads, or waits for
    # a lock on it: it does not come to the stop.
    argv = (runs, str(tmp_path / "entered"), "0.2", held)
    c = Child(str(tmp_path / "held.sock"), *argv, module="child_stuck")
    try:
        if how == "sigterm":
            c.proc.send_signal(signal.SIGTERM)
        else:
            c.proc.stdin.close()
        assert c.proc.wait(timeout=20) == 0
    finally:
        c.kill()
    assert not os.path.exists(c.path)


@pytest.mark.parametrize("runs", ["child", "run"])
def test_a_second_interrupt_does_not_lift_the_limit(tmp_path, runs):
    # Ctrl-C again, for the handler hangs: it leaves the stop by an exception, and
    # Python's own exit would wait for the handler's thread for good.
    entered = tmp_path / "entered"
    c = Child(
        str(tmp_path / "twice.sock"), runs, str(entered), "5", module="child_stuck"
    )
    try:
        with grpc.insecure_channel(c.address) as channel:
            asked = health_pb2.HealthCheckRequest(service="angzarr-readiness")
            ready = health_pb2_grpc.HealthStub(channel).Watch(asked, timeout=60)
            assert next(ready).status == health_pb2.HealthCheckResponse.SERVING
            parts = fx.delivery("counter", 1)
            call = fx.rpc(channel, parts)(iter(parts), timeout=60)
            deadline = time.monotonic() + STARTUP_TIMEOUT
            while not entered.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert entered.exists()
            c.proc.send_signal(signal.SIGINT)
            # The stop has begun, and waits for the handler.
            assert next(ready).status == health_pb2.HealthCheckResponse.NOT_SERVING
            code, _out, err = c.finish("sigint")
            call.cancel()
    finally:
        c.kill()
    assert "KeyboardInterrupt" in err
    assert code == 0


@pytest.mark.parametrize("runs", ["child", "run"])
def test_a_signal_to_a_fork_ends_the_fork_and_not_the_host(tmp_path, runs):
    # A handler may fork a worker, and end it by a signal. With the host's signal
    # handling the worker would ignore it, and the host would stop.
    argv = (runs, str(tmp_path / "entered"), "5", "fork")
    c = Child(str(tmp_path / "fork.sock"), *argv, module="child_stuck")
    try:
        with grpc.insecure_channel(c.address) as channel:
            assert len(fx.send(channel, fx.delivery("counter", 1), timeout=20)) == 1
        code, _out, err = c.finish("sigterm")
    finally:
        c.kill()
    assert code == 0, err


def test_a_relative_socket_path_is_bound_against_the_childs_directory():
    c = Child("child-relative.sock")
    try:
        assert os.path.exists(REPO / "child-relative.sock")
    finally:
        c.finish()
    assert not (REPO / "child-relative.sock").exists()


def test_a_child_that_cannot_bind_exits_with_nothing_on_stdout(tmp_path):
    # A socket path in a directory that does not exist cannot be bound.
    missing = tmp_path / "absent" / "child.sock"
    env = dict(os.environ, **{SOCKET_ENV: str(missing)})
    proc = subprocess.run(
        [sys.executable, "-m", "tests.router.child_counter"],
        cwd=REPO,
        env=env,
        stdin=subprocess.PIPE,
        capture_output=True,
        timeout=STARTUP_TIMEOUT,
        check=False,
    )
    assert proc.returncode != 0
    assert proc.stdout == b""
