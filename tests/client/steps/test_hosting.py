"""Step defs for parity/client/hosting.feature: the generic ComponentHost
serving components registered with the router binding over gRPC.

The "order" / "payment" aggregate components are framework-only fixtures:
hand-registered AggregateDispatch tables whose state and command are
well-known protobuf types, recording which component each command reached.
"""

from __future__ import annotations

import os
import pathlib
import threading
from dataclasses import dataclass, field

import grpc
import pytest
from google.protobuf import wrappers_pb2
from grpc_health.v1 import health_pb2, health_pb2_grpc
from pytest_bdd import given, parsers, scenarios, then, when

from angzarr_client import ComponentHost, ConfigurationError
from angzarr_client.proto.io.angzarr.component.v1 import command_handler_pb2_grpc
from angzarr_client.proto.io.angzarr.v1 import types_pb2
from angzarr_client.router import (
    AggregateDispatch,
    ProjectorDispatch,
    Rebuilder,
    Router,
    pack,
)

# The build version the hosts declare (ComponentHost(rules_version=...)).
TEST_RULES_VERSION = "0.0.0+test"

scenarios("parity/client/hosting.feature")

COMMAND_HANDLER_SERVICE = "io.angzarr.component.v1.CommandHandlerService"
REPORT_SERVICE = "test.hosting.OrderReportService"


@dataclass
class _World:
    tmp: pathlib.Path
    reached: list[tuple[str, str]] = field(default_factory=list)
    host: ComponentHost | None = None
    address: str = ""
    start_error: Exception | None = None
    registration_error: Exception | None = None
    component: AggregateDispatch | None = None
    socket_path: pathlib.Path | None = None
    release: threading.Event = field(default_factory=threading.Event)
    entered: threading.Event = field(default_factory=threading.Event)
    in_flight: list = field(default_factory=list)
    status_at_shutdown: int | None = None
    channels: list[grpc.Channel] = field(default_factory=list)

    def channel(self) -> grpc.Channel:
        target = self.address
        ch = grpc.insecure_channel(target)
        self.channels.append(ch)
        return ch


@pytest.fixture
def world(tmp_path, monkeypatch):
    for var in (
        "TRANSPORT_TYPE",
        "UDS_BASE_PATH",
        "SERVICE_NAME",
        "DOMAIN",
        "SAGA_NAME",
        "PROJECTOR_NAME",
        "PORT",
        "ANGZARR_BIND_ADDRESS",
    ):
        monkeypatch.delenv(var, raising=False)
    w = _World(tmp=tmp_path)
    yield w
    w.release.set()
    for ch in w.channels:
        ch.close()
    if w.host is not None:
        w.host.stop(grace=0)


def _described(dispatch: AggregateDispatch) -> tuple:
    """``dispatch`` and the descriptor it registers with."""
    return dispatch, types_pb2.ComponentDescriptor(
        name=dispatch.name, kind=dispatch.kind, rules_version=TEST_RULES_VERSION
    )


def _aggregate(world: _World, domain: str, block: bool = False) -> AggregateDispatch:
    dispatch = AggregateDispatch(
        name=f"{domain}-component",
        domain=domain,
        rebuilder=Rebuilder(wrappers_pb2.Int64Value),
    )

    def handle(command, state, cctx):
        world.reached.append(
            (domain, wrappers_pb2.StringValue.FromString(command.value).value)
        )
        if block:
            world.entered.set()
            world.release.wait(timeout=10)
        book = types_pb2.EventBook()
        book.pages.add().payload.CopyFrom(pack(wrappers_pb2.Int64Value(value=1)))
        return book

    dispatch.on_command("google.protobuf.StringValue", handle)
    return dispatch


def _command(domain: str, text: str) -> types_pb2.ContextualCommand:
    cc = types_pb2.ContextualCommand()
    cc.command.cover.aggregate = domain
    cc.command.cover.root.value = bytes(16)
    cc.command.page.command.payload.CopyFrom(pack(wrappers_pb2.StringValue(value=text)))
    return cc


def _new_host(world: _World, domain: str, block: bool = False) -> ComponentHost:
    world.host = ComponentHost(Router(), rules_version=TEST_RULES_VERSION)
    world.host.add_aggregate(*_described(_aggregate(world, domain, block=block)))
    return world.host


def _health(world: _World, service: str) -> int:
    stub = health_pb2_grpc.HealthStub(world.channel())
    return stub.Check(health_pb2.HealthCheckRequest(service=service), timeout=5).status


def _wait_serving(world: _World, service: str = "") -> None:
    status = None
    for _ in range(100):
        status = _health(world, service)
        if status == health_pb2.HealthCheckResponse.SERVING:
            return
        threading.Event().wait(0.05)
    raise AssertionError(f"health for {service!r} never became SERVING (last {status})")


def _socket_for(world: _World, feature_path: str) -> pathlib.Path:
    """The private socket standing in for the feature's path."""
    return world.tmp / pathlib.Path(feature_path).name


# --- Given -----------------------------------------------------------------


@given(
    parsers.parse(
        'a component host with an aggregate component for domain "{domain}" registered'
    )
)
def _host_one(world: _World, domain: str) -> None:
    _new_host(world, domain)


@given(
    parsers.parse(
        'a second component, an aggregate for domain "{domain}", registered on the '
        "same host"
    )
)
def _second_component(world: _World, domain: str) -> None:
    world.host.add_aggregate(*_described(_aggregate(world, domain)))


@given("a component host with no component registered")
def _host_none(world: _World) -> None:
    world.host = ComponentHost(Router(), rules_version=TEST_RULES_VERSION)


@given(
    parsers.parse(
        'a started component host with an aggregate component for domain "{domain}" registered'
    )
)
def _host_started(world: _World, domain: str) -> None:
    _new_host(world, domain, block=True)
    world.address = world.host.start(
        None if os.environ.get("TRANSPORT_TYPE") else "127.0.0.1:0"
    )
    _wait_serving(world)


@given(
    parsers.re(
        r'the transport environment selects (?P<transport>TCP|Unix socket) at "(?P<address>[^"]+)"'
    )
)
def _transport_env(world: _World, monkeypatch, transport: str, address: str) -> None:
    if transport == "TCP":
        monkeypatch.setenv("TRANSPORT_TYPE", "tcp")
        monkeypatch.setenv("ANGZARR_BIND_ADDRESS", address)
    else:
        path = _socket_for(world, address)
        world.socket_path = path
        monkeypatch.setenv("TRANSPORT_TYPE", "uds")
        monkeypatch.setenv("UDS_BASE_PATH", str(path.parent))
        monkeypatch.setenv("SERVICE_NAME", path.stem)


@given(
    parsers.parse("an application-defined gRPC service {name} registered on the host")
)
def _app_service(world: _World, name: str) -> None:
    def report(request: bytes, context) -> bytes:
        return b"report:" + request

    handler = grpc.method_handlers_generic_handler(
        REPORT_SERVICE,
        {"Report": grpc.unary_unary_rpc_method_handler(report)},
    )
    world.host.add_service(
        lambda h, server: server.add_generic_rpc_handlers((h,)), handler, REPORT_SERVICE
    )


@given(
    parsers.parse(
        'a component host whose aggregate component "{name}" for domain "{domain}" '
        'reports rules version "{version}"'
    )
)
def _host_reporting(world: _World, name: str, domain: str, version: str) -> None:
    world.host = ComponentHost(Router(), rules_version=version)
    world.component = _aggregate(world, domain)
    world.component.name = name


@given("a component host")
def _host_bare(world: _World) -> None:
    world.host = ComponentHost(Router(), rules_version=TEST_RULES_VERSION)


# --- When ------------------------------------------------------------------


@when(
    parsers.parse('a projector component "{name}" naming no input domain is registered')
)
def _register_sourceless_projector(world: _World, name: str) -> None:
    # A hand-written descriptor: describe() refuses such a table too.
    dispatch = ProjectorDispatch(name, wrappers_pb2.Int64Value)
    descriptor = types_pb2.ComponentDescriptor(
        name=name, kind=dispatch.kind, rules_version=TEST_RULES_VERSION
    )
    try:
        world.host.add_projector(dispatch, descriptor)
    except ConfigurationError as err:
        world.registration_error = err


@when(
    parsers.parse(
        'the component is registered with a descriptor carrying rules version "{version}"'
    )
)
def _register_described(world: _World, version: str) -> None:
    descriptor = types_pb2.ComponentDescriptor(
        name=world.component.name, kind=world.component.kind, rules_version=version
    )
    try:
        world.host.add_aggregate(world.component, descriptor)
    except ConfigurationError as err:
        world.registration_error = err


@when("the host starts on a TCP port")
def _start_tcp(world: _World) -> None:
    world.address = world.host.start("127.0.0.1:0")


@when("the host starts")
def _start_env(world: _World) -> None:
    try:
        world.address = world.host.start()
    except ConfigurationError as exc:
        world.start_error = exc


@when("shutdown begins")
def _shutdown_begins(world: _World) -> None:
    stub = command_handler_pb2_grpc.CommandHandlerServiceStub(world.channel())
    call = stub.Handle.future(_command("order", "in-flight"), timeout=10)
    world.in_flight.append(call)
    assert world.entered.wait(
        timeout=5
    ), "the in-flight call never reached the component"
    stopper = threading.Thread(target=world.host.stop, kwargs={"grace": 10})
    stopper.start()
    for _ in range(100):
        world.status_at_shutdown = world.host.health_status("")
        if world.status_at_shutdown == health_pb2.HealthCheckResponse.NOT_SERVING:
            break
        threading.Event().wait(0.02)
    world.in_flight.append(stopper)


@when("the host shuts down")
def _shuts_down(world: _World) -> None:
    world.host.stop(grace=1)


# --- Then ------------------------------------------------------------------


@then("CommandHandlerService is served on that port")
def _ch_served(world: _World) -> None:
    resp = command_handler_pb2_grpc.CommandHandlerServiceStub(world.channel()).Handle(
        _command("order", "probe"), timeout=5
    )
    assert len(resp.events.pages) == 1


@then(
    parsers.re(
        r'a ContextualCommand for domain "(?P<domain>\w+)"( sent to CommandHandlerService.Handle)? '
        r"reaches the (?P<component>\w+) component"
    )
)
def _reaches(world: _World, domain: str, component: str) -> None:
    text = f"to-{domain}"
    resp = command_handler_pb2_grpc.CommandHandlerServiceStub(world.channel()).Handle(
        _command(domain, text), timeout=5
    )
    assert len(resp.events.pages) == 1
    assert (component, text) in world.reached
    assert all(d == component for d, t in world.reached if t == text)


@then(
    parsers.re(
        r'the host listens on (?P<transport>TCP|Unix socket) at "(?P<address>[^"]+)"'
    )
)
def _listens(world: _World, transport: str, address: str) -> None:
    if transport == "TCP":
        host, _, port = world.address.rpartition(":")
        assert host == address.rpartition(":")[0]
        assert port.isdigit() and int(port) > 0
    else:
        path = _socket_for(world, address)
        assert world.address == f"unix:{path}"
        assert path.exists()
    _ch_served(world)


@then(
    "the overall server's health status is SERVING only after the component's "
    "service is listening"
)
def _serving_after_listening(world: _World) -> None:
    assert (
        world.host.health_history("")[0] == health_pb2.HealthCheckResponse.NOT_SERVING
    )
    _wait_serving(world)
    _ch_served(world)


@then(parsers.parse("the gRPC health service reports SERVING for {service}"))
def _serving_for(world: _World, service: str) -> None:
    names = {
        "CommandHandlerService": COMMAND_HANDLER_SERVICE,
        "OrderReportService": REPORT_SERVICE,
    }
    _wait_serving(world, names[service])


@then("the gRPC health service reports NOT_SERVING for the overall server")
def _not_serving(world: _World) -> None:
    assert world.status_at_shutdown == health_pb2.HealthCheckResponse.NOT_SERVING


@then("in-flight calls complete before the server stops")
def _in_flight_complete(world: _World) -> None:
    call, stopper = world.in_flight
    assert stopper.is_alive(), "the server stopped while a call was in flight"
    world.release.set()
    resp = call.result(timeout=10)
    assert len(resp.events.pages) == 1
    stopper.join(timeout=15)
    assert not stopper.is_alive()


@then(parsers.parse('"{path}" no longer exists'))
def _socket_removed(world: _World, path: str) -> None:
    sock = _socket_for(world, path)
    assert world.address == f"unix:{sock}"
    assert not sock.exists()


@then(parsers.parse("{name} is served on that port alongside CommandHandlerService"))
def _app_served(world: _World, name: str) -> None:
    call = world.channel().unary_unary(f"/{REPORT_SERVICE}/Report")
    assert call(b"x", timeout=5) == b"report:x"
    _ch_served(world)


@then("starting fails with a configuration error naming both components")
def _config_error_naming_both(world: _World) -> None:
    assert isinstance(world.start_error, ConfigurationError)
    assert world.start_error.code == "ANGZARR_REASON_DUPLICATE_COMPONENT"
    assert world.start_error.details == {
        "registered": "order-component",
        "refused": "payment-component",
    }


@then(
    parsers.parse(
        'the registration fails with reason {reason}, component "{component}", '
        'described "{described}" and reported "{reported}"'
    )
)
def _registration_refused(
    world: _World, reason: str, component: str, described: str, reported: str
) -> None:
    assert isinstance(world.registration_error, ConfigurationError)
    assert world.registration_error.code == reason
    assert world.registration_error.details == {
        "component": component,
        "described": described,
        "reported": reported,
    }


@then(
    parsers.parse(
        'the registration fails with reason {reason} and component "{component}"'
    )
)
def _registration_refused_naming(world: _World, reason: str, component: str) -> None:
    assert isinstance(world.registration_error, ConfigurationError)
    assert world.registration_error.code == reason
    assert world.registration_error.details == {"component": component}


@then("no component is registered")
def _none_registered(world: _World) -> None:
    assert world.host.descriptor is None
    with pytest.raises(ConfigurationError) as info:
        world.host.start("127.0.0.1:0")
    assert info.value.code == "ANGZARR_REASON_NO_COMPONENTS_REGISTERED"


@then("no service is served")
def _nothing_served(world: _World) -> None:
    assert world.address == ""
    assert world.host.health_status() is None


@then("starting fails with a configuration error")
def _config_error(world: _World) -> None:
    assert isinstance(world.start_error, ConfigurationError)
    assert world.start_error.code == "ANGZARR_REASON_NO_COMPONENTS_REGISTERED"
