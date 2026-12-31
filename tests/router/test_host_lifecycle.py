"""ComponentHost lifecycle, worker pool, logging and readiness wiring.

Why it exists: the host owns threads, a server and readiness. Its worker
pool must bound dispatch, stop must drain within the grace, every failure
must travel coded and be logged under the host's module name, and run() must
restore the signal handlers it installs.

A scripted router double stands in for the router where a test needs to
control dispatch (block it, fail it with a chosen coded error, or see the
arguments the host passes); the host's contract over the router is the
duck-typed ``register_*`` / ``dispatch_*`` surface.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import signal
import threading
import time
from concurrent import futures
from contextlib import contextmanager
from types import SimpleNamespace

import grpc
import pytest
from grpc_health.v1 import health_pb2

from angzarr import ComponentHost, ConfigurationError
from angzarr import _log_fields as log_fields
from angzarr.host import (
    COMMAND_HANDLER_SERVICE,
    COMPONENT_SERVICE,
    POLICY_SERVICE,
    _Dispatcher,
)
from angzarr.proto.io.angzarr.component.v1 import (
    command_handler_pb2,
    policy_pb2,
    projector_pb2,
)
from angzarr.proto.io.angzarr.v1 import types_pb2
from angzarr.readiness import LIVENESS_SERVICE, READINESS_SERVICE
from angzarr.router import CodedError, GrpcCode, Router

from . import contract as fx
from .contract import TEST_PROGRAM_VERSION, described
from .gen import counter_pb2
from .test_host import _counter_host, _error_info, _wait_serving

# The descriptor a scripted component registers with.
_DESCRIPTOR = types_pb2.ComponentDescriptor(
    name="Scripted", program_version=TEST_PROGRAM_VERSION
)
_SERVING = health_pb2.HealthCheckResponse.SERVING
_NOT_SERVING = health_pb2.HealthCheckResponse.NOT_SERVING
_LOOP_THREAD = "angzarr-component-host"

_RESPONSES = {
    "dispatch_handle": command_handler_pb2.HandleResponse,
    "dispatch_record": command_handler_pb2.RecordResponse,
    "dispatch_react": policy_pb2.ReactResponse,
    "dispatch_handle_refusal": policy_pb2.HandleRefusalResponse,
    "dispatch_project": projector_pb2.ProjectResponse,
}


class _ScriptedRouter:
    """A router double: records every dispatch the host makes and answers it
    with ``answer(kind, *args)``."""

    def __init__(self, answer) -> None:
        self.answer = answer
        self.calls: list[tuple[str, tuple]] = []

    def _run(self, kind: str, *args):
        self.calls.append((kind, args))
        return self.answer(kind, *args)

    def register_aggregate(self, dispatch) -> None:
        pass

    def register_policy(self, dispatch) -> None:
        pass

    def register_projector(self, dispatch) -> None:
        pass

    def close(self) -> None:
        pass

    def __getattr__(self, name: str):
        # Every dispatch_* verb the host calls is recorded and answered.
        if name in _RESPONSES:
            return lambda request: self._run(name, request)
        raise AttributeError(name)


def _empty_response(kind, *args):
    return _RESPONSES[kind]()


class _Gate:
    """A dispatch answer that blocks until released, tracking how many
    dispatches run at once. ``release`` lets every waiter go; ``releases``
    holds per-domain events for calls told apart by command cover domain."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.entered = threading.Event()
        self.release = threading.Event()
        self.releases: dict[str, threading.Event] = {}
        self.finished_at: list[float] = []

    def __call__(self, kind, *args):
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        self.entered.set()
        domain = args[-1].command.cover.aggregate if kind == "dispatch_handle" else ""
        (self.releases.get(domain) or self.release).wait(20)
        with self.lock:
            self.active -= 1
        self.finished_at.append(time.monotonic())
        return _RESPONSES[kind]()


_RECORDS_OWN = {*vars(logging.makeLogRecord({})), "message", "asctime", "taskName"}


@pytest.fixture
def logged(caplog):
    """The lines that the host logged so far: level, key, fields, and what
    escaped, as Python shows it."""
    caplog.set_level(logging.INFO, "angzarr.host")

    def lines() -> list[tuple]:
        return [
            (
                record.levelname,
                record.getMessage(),
                {k: v for k, v in vars(record).items() if k not in _RECORDS_OWN},
                repr(record.exc_info[1]) if record.exc_info else None,
            )
            for record in caplog.records
            if record.name == "angzarr.host"
        ]

    return lines


def _within(fn, timeout: float = 10.0):
    """Run ``fn`` on a helper thread; fail rather than hang if it does not
    return within ``timeout``."""
    box: dict = {}

    def target():
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 — re-raised below
            box["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"did not return within {timeout}s"
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


@pytest.fixture(autouse=True)
def exits(monkeypatch):
    """The statuses :meth:`ComponentHost.run` ended the process with, which
    would end these tests with it."""
    statuses: list[int] = []
    monkeypatch.setattr(os, "_exit", statuses.append)
    yield statuses
    # One that came to its limit later would end the test run, with status 0.
    _limits_ended()


def _limits_ended() -> None:
    """Wait until no limit on a stop is running any more."""
    for thread in threading.enumerate():
        if thread.name == "angzarr-end":
            thread.join(10)
            assert not thread.is_alive()


@pytest.fixture
def hosts():
    """Start hosts on free local ports (guarded against hangs); stop them all
    after the test."""
    started: list[ComponentHost] = []
    channels: list[grpc.Channel] = []

    def start(host: ComponentHost, address: str = "127.0.0.1:0", serving=True):
        started.append(host)
        bound = _within(lambda: host.start(address))
        channel = grpc.insecure_channel(bound)
        channels.append(channel)
        if serving:
            _wait_serving(channel)
        return channel

    yield start
    for channel in channels:
        channel.close()
    for host in started:
        _within(lambda h=host: h.stop(grace=0), timeout=30)


def _aggregate_host(answer, **kwargs) -> tuple[ComponentHost, _ScriptedRouter]:
    router = _ScriptedRouter(answer)
    host = ComponentHost(router, program_version=TEST_PROGRAM_VERSION, **kwargs)
    host.add_aggregate(SimpleNamespace(domain="counter"), _DESCRIPTOR)
    return host, router


def _command(domain: str = "counter"):
    parts = fx.increase_command(1)
    fx.input_book(parts).cover.aggregate = domain
    return parts


def _in_flight(channel, parts, timeout=5):
    """A command's call, started and not waited for."""
    return fx.rpc(channel, parts).future(iter(parts), timeout=timeout)


def _seen_cancelled(monkeypatch) -> threading.Event:
    """Set once the host has seen that a caller gave its call up."""
    cancelled = threading.Event()
    call = _Dispatcher.call

    async def watched(self, *args):
        try:
            return await call(self, *args)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(_Dispatcher, "call", watched)
    return cancelled


def _loop_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == _LOOP_THREAD]


# --- worker pool -------------------------------------------------------------


def test_dispatch_runs_on_the_hosts_dispatch_workers(hosts):
    seen: list[str] = []

    def answer(kind, *args):
        seen.append(threading.current_thread().name)
        return _RESPONSES[kind]()

    host, _router = _aggregate_host(answer)
    channel = hosts(host)
    fx.send(channel, _command())
    assert len(seen) == 1
    assert re.fullmatch(r"angzarr-dispatch_\d+", seen[0]), seen


@pytest.mark.parametrize(
    ("kwargs", "calls", "bound"),
    [({}, 20, 16), ({"max_workers": 2}, 5, 2)],
    ids=["default-16", "explicit-2"],
)
def test_max_workers_bounds_concurrent_dispatches(hosts, kwargs, calls, bound):
    gate = _Gate()
    host, _router = _aggregate_host(gate, **kwargs)
    channel = hosts(host)
    futures = [_in_flight(channel, _command(), 20) for _ in range(calls)]
    try:
        assert _until(lambda: gate.active >= bound)
        time.sleep(0.3)
        assert (gate.active, gate.peak) == (bound, bound)
    finally:
        gate.release.set()
    assert all(f.result() == command_handler_pb2.HandleResponse() for f in futures)
    assert gate.peak == bound


def test_stop_ends_with_the_grace_though_a_dispatch_still_runs(hosts):
    # A handler that never returns would otherwise hold the stop for good.
    gate = _Gate()
    host, _router = _aggregate_host(gate)
    channel = hosts(host)
    future = _in_flight(channel, _command(), 10)
    assert gate.entered.wait(5)
    try:
        _within(lambda: host.stop(grace=0))
        assert (gate.active, gate.finished_at) == (1, [])
        assert host.wait(timeout=0)
        assert _outcome(future) == grpc.StatusCode.UNAVAILABLE
    finally:
        gate.release.set()


def test_a_dispatch_whose_caller_gave_up_has_the_rest_of_the_grace(monkeypatch, hosts):
    # No call is in flight any more, but its handler is still at work: ended
    # there, it is cut off in the middle of what it writes.
    cancelled = _seen_cancelled(monkeypatch)
    gate = _Gate()
    host, _router = _aggregate_host(gate)
    channel = hosts(host)
    future = _in_flight(channel, _command())
    assert gate.entered.wait(5)
    assert future.cancel()
    assert cancelled.wait(5)
    stopper = threading.Thread(target=host.stop, kwargs={"grace": 20}, daemon=True)
    stopper.start()
    try:
        # The server is down; only the handler is left.
        assert _until(lambda: host.health_status(LIVENESS_SERVICE) == _NOT_SERVING)
    finally:
        gate.release.set()
    stopper.join(10)
    assert not stopper.is_alive()
    assert len(gate.finished_at) == 1


def test_stop_lets_an_in_flight_call_finish_and_stays_not_serving(monkeypatch, hosts):
    monkeypatch.setenv("ANGZARR_READINESS_PROBE_INTERVAL", "0.02")
    gate = _Gate()
    host, _router = _aggregate_host(gate)
    channel = hosts(host)
    future = _in_flight(channel, _command(), 5)
    assert gate.entered.wait(5)
    before = len(host.health_history(""))
    alive = host.health_history(LIVENESS_SERVICE)
    stopper = threading.Thread(target=host.stop, kwargs={"grace": 5}, daemon=True)
    stopper.start()
    # The drain has begun: nothing new is to be sent, and nobody is to restart
    # what is only finishing its work.
    assert _until(lambda: host.health_status(READINESS_SERVICE) == _NOT_SERVING)
    time.sleep(0.3)
    assert host.health_history(LIVENESS_SERVICE) == alive == [_SERVING]
    gate.release.set()
    assert future.result() == command_handler_pb2.HandleResponse()
    stopper.join(10)
    assert not stopper.is_alive()
    during_stop = host.health_history("")[before:]
    first_down = during_stop.index(_NOT_SERVING)
    assert during_stop[first_down:] == [_NOT_SERVING]
    assert host.health_history(LIVENESS_SERVICE) == [_SERVING, _NOT_SERVING]


def _two_calls_racing_the_grace(channel, gate):
    """Put two calls in flight: one releasable at 'early', one at 'late'."""
    gate.releases = {"early": threading.Event(), "late": threading.Event()}
    early = _in_flight(channel, _command("early"), 20)
    late = _in_flight(channel, _command("late"), 20)
    assert _until(lambda: gate.active == 2)
    return early, late


@contextmanager
def _released_around_five_seconds(gate):
    """Release the two calls on either side of five seconds from now."""
    timers = [
        threading.Timer(4.5, gate.releases["early"].set),
        threading.Timer(5.5, gate.releases["late"].set),
    ]
    for timer in timers:
        timer.start()
    yield
    for timer in timers:
        timer.join()


def _outcome(future) -> grpc.StatusCode:
    try:
        future.result()
    except grpc.RpcError as err:
        return err.code()
    return grpc.StatusCode.OK


def test_stop_grace_defaults_to_five_seconds(hosts):
    gate = _Gate()
    host, _router = _aggregate_host(gate)
    channel = hosts(host)
    early, late = _two_calls_racing_the_grace(channel, gate)
    with _released_around_five_seconds(gate):
        _within(host.stop, timeout=15)
        outcomes = (_outcome(early), _outcome(late))
    assert outcomes == (grpc.StatusCode.OK, grpc.StatusCode.UNAVAILABLE)


# --- dispatch failures and the logger ---------------------------------------


def test_a_dispatch_failure_is_logged_with_what_escaped(hosts, logged):

    def answer(kind, *args):
        raise RuntimeError("boom")

    host, _router = _aggregate_host(answer)
    channel = hosts(host)
    with pytest.raises(grpc.RpcError):
        fx.send(channel, _command())
    assert logged() == [("ERROR", "dispatch_failed", {}, "RuntimeError('boom')")]


@pytest.mark.parametrize(
    ("text", "arrives"),
    [
        ("a" * 9000, "a[...]"),
        ("a" * 1_000_000, "a[...]"),
        ("\u20ac" * 9000, "\u20ac[...]"),
        ("a\udcff", "a\ufffd"),
    ],
    ids=["9000", "1000000", "euro", "surrogate"],
)
def test_an_error_whose_text_cannot_travel_arrives_under_its_status_and_key(
    hosts, logged, text, arrives
):
    # Sent as it is, gRPC answers RESOURCE_EXHAUSTED or UNKNOWN in its place:
    # another class to the caller, and no key. The whole text is in the log.
    failed = CodedError("LEDGER_FAILED", GrpcCode.FAILED_PRECONDITION, {"text": text})

    def answer(kind, *args):
        raise failed

    host, _router = _aggregate_host(answer)
    channel = hosts(host)
    with pytest.raises(grpc.RpcError) as err:
        fx.send(channel, _command())
    assert err.value.code() == grpc.StatusCode.FAILED_PRECONDITION
    info = _error_info(err.value)
    assert info.reason == "LEDGER_FAILED"
    assert info.metadata["text"].endswith(arrives)
    whole = str(failed).encode(errors="backslashreplace").decode()
    assert logged() == [
        (
            "ERROR",
            "error_shortened",
            {
                log_fields.ERROR_TYPE: "LEDGER_FAILED",
                log_fields.EXCEPTION_MESSAGE: whole,
            },
            None,
        )
    ]


def test_a_crash_whose_text_is_no_utf8_is_logged_and_answered(hosts, logged):
    # A stream that takes UTF-8 alone would fail on it, and the call with it.
    def answer(kind, *args):
        raise RuntimeError("a\udcff")

    host, _router = _aggregate_host(answer)
    channel = hosts(host)
    with pytest.raises(grpc.RpcError) as err:
        fx.send(channel, _command())
    assert err.value.code() == grpc.StatusCode.UNAVAILABLE
    escaped = repr(RuntimeError("a\udcff"))
    assert logged() == [("ERROR", "dispatch_failed", {}, escaped)]


def _cancelled_coroutine():
    """What an ``async`` handler run to its end from a thread raises when its
    own work was cancelled."""

    async def handler():
        raise asyncio.CancelledError

    asyncio.run(handler())


def _raising(exc: BaseException):
    def handler():
        raise exc

    return handler


@pytest.mark.parametrize(
    "handler",
    [
        _raising(SystemExit(3)),
        _raising(KeyboardInterrupt()),
        _raising(asyncio.CancelledError()),
        _raising(futures.CancelledError()),
        _cancelled_coroutine,
    ],
    ids=["exit", "interrupt", "cancelled", "future-cancelled", "coroutine"],
)
def test_a_handler_that_ends_its_thread_is_a_crash_and_the_host_serves_on(
    hosts, logged, handler
):
    # None of these is an Exception to the event loop: unanswered, the caller
    # waits for its deadline, and an exit takes the server's own thread along.
    behaviours = [handler]

    def answer(kind, *args):
        if behaviours:
            behaviours.pop()()
        return _RESPONSES[kind]()

    host, _router = _aggregate_host(answer)
    channel = hosts(host)
    with pytest.raises(grpc.RpcError) as err:
        fx.send(channel, _command())
    assert err.value.code() == grpc.StatusCode.UNAVAILABLE
    info = _error_info(err.value)
    assert (info.reason, dict(info.metadata)) == (
        "ANGZARR_REASON_UNHANDLED_HANDLER_ERROR",
        {"cause": "ANGZARR_REASON_HANDLER_PANICKED"},
    )
    assert [line[:2] for line in logged()] == [("ERROR", "dispatch_failed")]
    assert fx.send(channel, _command()) == command_handler_pb2.HandleResponse()
    assert host.health_status(READINESS_SERVICE) == _SERVING


def test_a_call_its_caller_cancels_is_no_failure_of_the_handler(
    monkeypatch, hosts, logged
):
    # The loop's own cancellation: answered as a crash, every caller that gave
    # up would read in the log as a broken handler.
    cancelled = _seen_cancelled(monkeypatch)
    gate = _Gate()
    host, _router = _aggregate_host(gate)
    channel = hosts(host)
    future = _in_flight(channel, _command())
    assert gate.entered.wait(5)
    assert future.cancel()
    assert cancelled.wait(5)
    gate.release.set()
    assert fx.send(channel, _command()) == command_handler_pb2.HandleResponse()
    assert logged() == []


# --- every servicer reports a coded failure ---------------------------------

_FAILED = CodedError(
    code="SCRIPTED_FAILURE",
    grpc=GrpcCode.FAILED_PRECONDITION,
    extras={"k": "v"},
)


def _fail(kind, *args):
    raise _FAILED


def _register(kind: str, host: ComponentHost) -> None:
    getattr(host, f"add_{kind}")(SimpleNamespace(name="scripted"), _DESCRIPTOR)


_PAGES = fx.event_pages(counter_pb2.Increased(), [0])
_COVER = fx.cover_of("counter", "c-1")

# Each call of a component: its kind and what it is sent.
_CALLS = {
    "handle": ("aggregate", _command()),
    "record": ("aggregate", fx.ledger_fact("Increased", 0)),
    "react": ("policy", fx.react_parts(_COVER, _PAGES)),
    "handle_refusal": ("policy", [types_pb2.RefusedCommand()]),
    "project": ("projector", fx.project_parts(_COVER, _PAGES)),
}


@pytest.mark.parametrize("call", sorted(_CALLS))
def test_every_rpc_reports_a_coded_router_failure_as_its_status(hosts, call):
    kind, parts = _CALLS[call]
    host = ComponentHost(_ScriptedRouter(_fail), program_version=TEST_PROGRAM_VERSION)
    _register(kind, host)
    channel = hosts(host)
    with pytest.raises(grpc.RpcError) as err:
        fx.send(channel, parts)
    assert err.value.code() == grpc.StatusCode.FAILED_PRECONDITION
    assert err.value.details() == "SCRIPTED_FAILURE"
    info = _error_info(err.value)
    assert (info.reason, dict(info.metadata)) == ("SCRIPTED_FAILURE", {"k": "v"})


_UNIMPLEMENTED = CodedError(
    code="ANGZARR_REASON_NO_COMPONENT_OF_KIND", grpc=GrpcCode.UNIMPLEMENTED
)


@pytest.mark.parametrize("call", ["handle", "react"])
def test_an_unimplemented_dispatch_is_reported_not_acknowledged(hosts, call):
    kind, parts = _CALLS[call]

    def answer(_kind, *args):
        raise _UNIMPLEMENTED

    host = ComponentHost(_ScriptedRouter(answer), program_version=TEST_PROGRAM_VERSION)
    _register(kind, host)
    channel = hosts(host)
    with pytest.raises(grpc.RpcError) as err:
        fx.send(channel, parts)
    assert err.value.code() == grpc.StatusCode.UNIMPLEMENTED
    assert _error_info(err.value).reason == "ANGZARR_REASON_NO_COMPONENT_OF_KIND"


def test_a_policy_answers_no_output_to_an_event_it_does_not_consume(hosts):
    host = ComponentHost(Router(), program_version=TEST_PROGRAM_VERSION)
    host.add_policy(*described(fx.order_policy([])))
    parts = fx.policy_event_source("test.counter.Unconsumed", 3)
    assert fx.send(hosts(host), parts) == [policy_pb2.ReactResponse(sequence=fx.seq(3))]


# --- state before start, exact configuration errors -------------------------


def test_an_unstarted_host_has_no_address_and_no_health():
    host = _counter_host()
    try:
        assert host.address == ""
        assert host.health_status() is None
        assert host.health_history() == []
    finally:
        host.stop()


def test_wait_returns_false_when_the_timeout_elapses():
    host = _counter_host()
    try:
        assert _within(lambda: host.wait(timeout=0.05), timeout=5) is False
    finally:
        host.stop()


def test_health_defaults_to_the_overall_server(hosts):
    host = _counter_host()
    hosts(host)
    assert host.health_status() == _SERVING
    assert host.health_history() == host.health_history("")
    assert host.health_history()[0] == _NOT_SERVING


def test_configuration_errors_name_the_problem():
    with pytest.raises(ConfigurationError) as err:
        _counter_host().add_service(lambda s, server: None, object(), "")
    assert str(err.value) == "HOST_SERVICE_UNNAMED"
    assert err.value.message == "an application service needs its full service name"
    host = _counter_host()
    _within(lambda: host.start("127.0.0.1:0"))
    try:
        with pytest.raises(ConfigurationError) as err:
            host.start("127.0.0.1:0")
        assert str(err.value) == "HOST_ALREADY_STARTED"
        assert err.value.message == "the host is already started"
    finally:
        _within(lambda: host.stop(grace=0))


def test_stop_after_a_failed_start_completes():
    host = _counter_host()
    with pytest.raises(Exception):  # noqa: B017 — grpc reports the bind failure
        _within(lambda: host.start("256.0.0.1:1"))
    _within(host.stop)
    assert host.wait(timeout=0)
    assert _loop_threads() == []


# --- event-loop thread and bound address -------------------------------------


def test_the_host_serves_from_one_named_daemon_loop_thread():
    # Started from the (non-daemon) main thread, so the loop thread's daemon
    # flag is the host's choice rather than inherited.
    assert threading.current_thread() is threading.main_thread()
    host = _counter_host()
    host.start("127.0.0.1:0")
    try:
        loops = _loop_threads()
        assert len(loops) == 1
        assert loops[0].daemon is True
    finally:
        _within(lambda: host.stop(grace=0))
    assert _loop_threads() == []


def test_an_ipv6_address_is_reported_with_its_bound_port(hosts):
    host = _counter_host()
    hosts(host, "[::1]:0")
    host_part, _, port = host.address.rpartition(":")
    assert host_part == "[::1]"
    assert int(port) > 0


# --- readiness probes ---------------------------------------------------------


@pytest.fixture
def fast_probes(monkeypatch):
    monkeypatch.setenv("ANGZARR_READINESS_PROBE_INTERVAL", "0.02")
    monkeypatch.setenv("ANGZARR_READINESS_PROBE_TIMEOUT", "0.2")


def _policy_host() -> ComponentHost:
    host = ComponentHost(Router(), program_version=TEST_PROGRAM_VERSION)
    host.add_policy(*described(fx.order_policy([])))
    return host


def test_the_host_takes_no_sync_output_domains():
    # Readiness is plain SERVING / NOT_SERVING (parity/client/hosting.feature):
    # no command-target supervision.
    with pytest.raises(TypeError):
        ComponentHost(
            Router(),
            program_version=TEST_PROGRAM_VERSION,
            sync_output_domains=["orders"],
        )


def test_a_policy_host_serves_whatever_the_bus_endpoint(
    monkeypatch, fast_probes, tmp_path, hosts
):
    monkeypatch.setenv("ANGZARR_BUS_ENDPOINT", f"unix:{tmp_path}/bus.sock")
    host = _policy_host()
    hosts(host, serving=False)
    assert _until(lambda: host.health_status(POLICY_SERVICE) == _SERVING)


# --- run() ---------------------------------------------------------------------


def _run_in_main_thread(host: ComponentHost, script, **run_kwargs) -> None:
    """Run ``host.run`` here (signals need the main thread) while ``script``
    drives it from a helper thread once the host is serving."""
    failures: list[BaseException] = []

    def drive():
        try:
            assert _until(lambda: host.address != "", timeout=10)
            channel = grpc.insecure_channel(host.address)
            try:
                _wait_serving(channel)
                script(channel)
            finally:
                channel.close()
        except BaseException as exc:  # noqa: BLE001 — reported below
            failures.append(exc)
            if not host.wait(timeout=0):
                os.kill(os.getpid(), signal.SIGTERM)

    driver = threading.Thread(target=drive, daemon=True)
    driver.start()
    host.run("127.0.0.1:0", **run_kwargs)
    driver.join(30)
    assert not driver.is_alive()
    if failures:
        raise failures[0]


def test_run_logs_start_and_shutdown_and_restores_signal_handlers(exits, logged):
    gate = _Gate()
    host, _router = _aggregate_host(gate)
    previous = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    outcome: dict = {}

    def script(channel):
        future = _in_flight(channel, _command(), 10)
        assert gate.entered.wait(5)
        os.kill(os.getpid(), signal.SIGTERM)
        outcome["code"] = _outcome(future)

    try:
        _run_in_main_thread(host, script, grace=0)
    finally:
        gate.release.set()
    # grace=0 reaches stop(): the in-flight call is cut off, not awaited.
    assert outcome["code"] == grpc.StatusCode.UNAVAILABLE
    # Its handler still runs, and Python's own exit would wait for it.
    assert exits == [0]
    address = logged()[0][2][log_fields.LISTEN]
    assert address.startswith("127.0.0.1:")
    assert logged() == [
        (
            "INFO",
            "server_started",
            {
                log_fields.SERVICES: [COMPONENT_SERVICE, COMMAND_HANDLER_SERVICE],
                log_fields.LISTEN: address,
            },
            None,
        ),
        (
            "INFO",
            "server_shutdown",
            {log_fields.SERVICES: [COMPONENT_SERVICE, COMMAND_HANDLER_SERVICE]},
            None,
        ),
    ]
    assert {s: signal.getsignal(s) for s in previous} == previous
    assert host.wait(timeout=0)


def test_run_grace_defaults_to_five_seconds(exits):
    gate = _Gate()
    host, _router = _aggregate_host(gate)
    outcomes: list[grpc.StatusCode] = []

    def script(channel):
        early, late = _two_calls_racing_the_grace(channel, gate)
        os.kill(os.getpid(), signal.SIGTERM)
        with _released_around_five_seconds(gate):
            outcomes.extend([_outcome(early), _outcome(late)])

    _run_in_main_thread(host, script)
    assert outcomes == [grpc.StatusCode.OK, grpc.StatusCode.UNAVAILABLE]
    assert exits == [0]


def test_run_stops_on_a_signal_delivered_to_another_thread():
    # The kernel may hand a process-directed SIGTERM to any thread; Python
    # runs the handler on the main thread only once that thread wakes.
    host = _counter_host()
    main = threading.main_thread().ident
    delivered: dict = {}
    # Fallback so a missed wakeup fails the test instead of hanging it;
    # cancelled once run() returns so it never signals a later test.
    fallback = threading.Timer(5.0, signal.pthread_kill, args=(main, signal.SIGTERM))

    def script(channel):
        delivered["at"] = time.monotonic()
        signal.pthread_kill(threading.get_ident(), signal.SIGTERM)
        fallback.start()

    try:
        _run_in_main_thread(host, script)
    finally:
        fallback.cancel()
        if fallback.is_alive():
            fallback.join(5)
    assert time.monotonic() - delivered["at"] < 3.0
    assert host.wait(timeout=0)


def test_run_honours_a_signal_that_arrives_while_the_host_is_starting(exits):
    # The handlers are installed before the server starts: a SIGTERM during
    # startup stops the host gracefully instead of hitting the default
    # disposition (process termination) or being lost.
    host = _counter_host()
    started = host.start

    def start_then_signal(address=None):
        bound = started(address)
        os.kill(os.getpid(), signal.SIGTERM)
        return bound

    host.start = start_then_signal
    host.run("127.0.0.1:0", grace=0)
    assert host.wait(timeout=0)
    assert host.health_status("") == _NOT_SERVING
    # With no handler left at work, the program goes on after it.
    assert exits == []


@pytest.mark.parametrize("at_work", [True, False])
def test_an_interrupt_in_the_stop_leaves_the_limit_to_a_handler_at_work(exits, at_work):
    # A program that catches the interrupt goes on: the limit is for the handler
    # alone, whose thread would keep the process, and must not end the program.
    gate = _Gate()
    host, _router = _aggregate_host(gate)
    stop = host.stop

    def interrupted(grace):
        stop(grace)
        raise KeyboardInterrupt

    host.stop = interrupted
    # Kept: a call that nobody holds is cancelled.
    calls = []

    def script(channel):
        if at_work:
            calls.append(_in_flight(channel, _command(), 10))
            assert gate.entered.wait(5)
        os.kill(os.getpid(), signal.SIGTERM)

    try:
        with pytest.raises(KeyboardInterrupt):
            _run_in_main_thread(host, script, grace=0)
        _limits_ended()
    finally:
        gate.release.set()
    assert gate.entered.is_set() == at_work
    assert exits == ([0] if at_work else [])


def test_run_with_a_failing_start_raises_and_restores_the_signal_handlers(logged):
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    host = ComponentHost(program_version=TEST_PROGRAM_VERSION)
    with pytest.raises(ConfigurationError):
        host.run("127.0.0.1:0")
    assert {sig: signal.getsignal(sig) for sig in previous} == previous
    assert host.wait(timeout=0)
    assert logged() == []
