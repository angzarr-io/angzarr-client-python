"""ComponentHost over gRPC with the handler-contract tier's components
(tests/router/contract.py).

Why it exists: the host is what the coordinator calls. Each component kind
must be served on its own service. A coded failure must travel as its key
and args (the status message is the key). Health must report readiness.
And one process must host one component.
"""

from __future__ import annotations

import os
import signal
import threading

import grpc
import pytest
from google.protobuf import any_pb2
from google.rpc import error_details_pb2, status_pb2
from grpc_health.v1 import health_pb2, health_pb2_grpc

from angzarr_client import ComponentHost, ConfigurationError
from angzarr_client.host import (
    COMMAND_HANDLER_SERVICE,
    COMPONENT_SERVICE,
    POLICY_SERVICE,
    PROCESS_MANAGER_SERVICE,
    PROJECTOR_SERVICE,
    UPCASTER_SERVICE,
    grpc_status_code,
)
from angzarr_client.proto.io.angzarr.component.v1 import (
    command_handler_pb2_grpc,
    component_pb2,
    component_pb2_grpc,
    policy_pb2,
    policy_pb2_grpc,
    process_manager_pb2_grpc,
    projector_pb2_grpc,
    upcaster_pb2,
    upcaster_pb2_grpc,
)
from angzarr_client.proto.io.angzarr.v1 import types_pb2
from angzarr_client.router import (
    CodedError,
    GrpcCode,
    Router,
    UpcasterDispatch,
    pack,
)

from . import contract as fx
from .contract import TEST_PROGRAM_VERSION, described
from .gen import counter_pb2

_SERVING = health_pb2.HealthCheckResponse.SERVING
_NOT_SERVING = health_pb2.HealthCheckResponse.NOT_SERVING


@pytest.fixture
def started():
    """Start a host on a free local port; stop every started host after the test."""
    hosts: list[ComponentHost] = []
    channels: list[grpc.Channel] = []

    def start(host: ComponentHost):
        hosts.append(host)
        address = host.start("127.0.0.1:0")
        channel = grpc.insecure_channel(address)
        channels.append(channel)
        _wait_serving(channel)
        return channel

    yield start
    for channel in channels:
        channel.close()
    for host in hosts:
        host.stop(grace=0)


def _wait_serving(channel, service: str = "") -> None:
    stub = health_pb2_grpc.HealthStub(channel)
    for _ in range(200):
        status = stub.Check(
            health_pb2.HealthCheckRequest(service=service), timeout=5
        ).status
        if status == _SERVING:
            return
        threading.Event().wait(0.02)
    raise AssertionError(f"{service!r} never SERVING")


def _counter_host(**kwargs) -> ComponentHost:
    host = ComponentHost(Router(), program_version=TEST_PROGRAM_VERSION, **kwargs)
    host.add_aggregate(*described(fx.counter_aggregate([])))
    return host


def _error_info(err: grpc.RpcError) -> error_details_pb2.ErrorInfo:
    raw = dict(err.trailing_metadata())["grpc-status-details-bin"]
    status = status_pb2.Status.FromString(raw)
    assert status.code == err.code().value[0]
    assert status.message == err.details()
    info = error_details_pb2.ErrorInfo()
    assert status.details[0].Unpack(info)
    return info


def _increased_book(aggregate: str, n: int = 1) -> types_pb2.EventBook:
    book = fx.prior_history(n)
    book.cover.CopyFrom(fx.cover_of(aggregate, f"{aggregate}-1"))
    return book


# --- CommandHandlerService ---------------------------------------------------


def test_handle_returns_the_routers_answer(started):
    channel = started(_counter_host())
    stub = command_handler_pb2_grpc.CommandHandlerServiceStub(channel)
    answer = stub.Handle(fx.increase_command(2), timeout=5)
    assert [fx.type_name(e) for e in answer.accepted.events] == [
        "test.counter.Increased",
        "test.counter.Increased",
    ]
    assert answer.rules_version == TEST_PROGRAM_VERSION


def test_a_typed_refusal_travels_as_an_ok_answer(started):
    # Decision 14.124: a refusal is a business answer, never a status.
    channel = started(_counter_host())
    stub = command_handler_pb2_grpc.CommandHandlerServiceStub(channel)
    answer = stub.Handle(fx.increase_command(0), timeout=5)
    assert answer.refused.type_url == "/test.counter.ValueNotPositive"


def test_an_unclassified_handler_failure_is_a_coded_internal_error(started):
    channel = started(_counter_host())
    stub = command_handler_pb2_grpc.CommandHandlerServiceStub(channel)
    with pytest.raises(grpc.RpcError) as err:
        stub.Handle(fx.failhard_command(), timeout=5)
    assert err.value.code() == grpc.StatusCode.INTERNAL
    assert err.value.details() == "ANGZARR_REASON_UNHANDLED_HANDLER_ERROR"
    info = _error_info(err.value)
    assert (info.reason, dict(info.metadata)) == (
        "ANGZARR_REASON_UNHANDLED_HANDLER_ERROR",
        {},
    )
    assert info.domain


def test_record_answers_a_fact_and_a_fact_without_a_handler_is_refused(started):
    channel = started(_counter_host())
    stub = command_handler_pb2_grpc.CommandHandlerServiceStub(channel)
    with pytest.raises(grpc.RpcError) as err:
        stub.Record(fx.ledger_fact("Increased", 0), timeout=5)
    assert err.value.code() == grpc.StatusCode.INTERNAL
    assert _error_info(err.value).reason == "ANGZARR_REASON_NO_FACT_HANDLER"
    ledger = ComponentHost(Router(), program_version=TEST_PROGRAM_VERSION)
    ledger.add_aggregate(*described(fx.ledger_aggregate([], [])))
    recorded = command_handler_pb2_grpc.CommandHandlerServiceStub(
        started(ledger)
    ).Record(fx.ledger_fact("Increased", 2), timeout=5)
    assert [fx.type_name(e) for e in recorded.accepted.events] == [
        "test.counter.Increased",
        "test.counter.CounterState",
    ]


# --- Policy / process manager / projector / upcaster -------------------------


def _policy_host(refusals: bool = False) -> ComponentHost:
    policy = fx.order_policy([])
    if refusals:
        policy.on_refused(lambda _c, _r, _ctx: [])
    host = ComponentHost(Router(), program_version=TEST_PROGRAM_VERSION)
    host.add_policy(*described(policy))
    return host


def test_policy_react_answers_each_events_outputs_naming_its_cause(started):
    channel = started(_policy_host())
    stub = policy_pb2_grpc.PolicyServiceStub(channel)
    answer = stub.React(
        policy_pb2.ReactRequest(events=_increased_book("counter", 2)), timeout=5
    )
    assert [o.cause.sequence for o in answer.outputs] == [0, 1]
    assert [fx.type_name(o.command) for o in answer.outputs] == [
        "test.counter.Reserve",
        "test.counter.Reserve",
    ]


def test_policy_react_to_refusal_answers_the_callbacks_outputs(started):
    channel = started(_policy_host(refusals=True))
    stub = policy_pb2_grpc.PolicyServiceStub(channel)
    refused = types_pb2.RefusedCommand()
    refused.command.page.payload.CopyFrom(pack(counter_pb2.Reserve()))
    assert stub.ReactToRefusal(refused, timeout=5) == policy_pb2.ReactResponse()


def test_policy_without_a_refusal_callback_answers_its_reason(started):
    channel = started(_policy_host())
    stub = policy_pb2_grpc.PolicyServiceStub(channel)
    refused = types_pb2.RefusedCommand()
    refused.command.page.payload.CopyFrom(pack(counter_pb2.Reserve()))
    with pytest.raises(grpc.RpcError) as err:
        stub.ReactToRefusal(refused, timeout=5)
    info = _error_info(err.value)
    assert info.reason == "ANGZARR_REASON_NO_REFUSAL_HANDLER"
    assert dict(info.metadata) == {"command_type": "/test.counter.Reserve"}


def _pm_host() -> ComponentHost:
    host = ComponentHost(Router(), program_version=TEST_PROGRAM_VERSION)
    host.add_process_manager(*described(fx.fulfillment_pm("", sends=True)))
    return host


def test_a_process_manager_is_served_on_process_manager_service(started):
    host = _pm_host()
    assert host.services == [COMPONENT_SERVICE, PROCESS_MANAGER_SERVICE]
    stub = process_manager_pb2_grpc.ProcessManagerServiceStub(started(host))
    answer = stub.React(fx.order_placed_delivery([3]), timeout=5)
    assert [fx.type_name(e.event) for e in answer.events] == [
        "orders.v1.FulfillmentStarted"
    ]
    assert [o.cause.sequence for o in answer.outputs] == [3]
    assert answer.rules_version == TEST_PROGRAM_VERSION


def test_projector_project_answers_the_projection(started):
    host = ComponentHost(Router(), program_version=TEST_PROGRAM_VERSION)
    host.add_projector(*described(fx.counter_projector("counter")))
    stub = projector_pb2_grpc.ProjectorServiceStub(started(host))
    answer = stub.Project(fx.delivery("counter", 2), timeout=5)
    assert counter_pb2.CounterProjectorState.FromString(
        answer.projection.value
    ) == counter_pb2.CounterProjectorState(count=2)


_LEGACY = "test.counter.v0.Increased"
_CURRENT = "test.counter.Increased"


def _legacy_page(sequence: int) -> types_pb2.EventPage:
    return types_pb2.EventPage(
        event=any_pb2.Any(type_url="/" + _LEGACY, value=bytes([sequence])),
        sequence=types_pb2.Sequence(sequence=sequence),
    )


def _upcaster(rule=None) -> UpcasterDispatch:
    """The counter's upcaster: its v0 event to the current one, keeping the
    bytes, unless ``rule`` replaces it."""

    def renamed(any):
        return any_pb2.Any(type_url="/" + _CURRENT, value=any.value)

    return UpcasterDispatch("counter-upcaster", "counter").rule(
        _LEGACY, [_CURRENT], rule or renamed
    )


def _raising(error: Exception):
    def rule(_any):
        raise error

    return rule


def _upcaster_host(upcaster: UpcasterDispatch) -> ComponentHost:
    """The counter's upcaster sidecar's host: the upcaster alone (decision
    14.39), part of the component named Counter."""
    host = ComponentHost(Router(), program_version=TEST_PROGRAM_VERSION)
    return host.add_upcaster(upcaster, "Counter")


def test_an_upcaster_only_host_serves_describe_upcast_and_health(started):
    # Decision 14.155: a sidecar serves ComponentService beside
    # UpcasterService, so its coordinator can pull its rules and route by
    # them; health covers both, or the coordinator waits on a service it
    # never sees ready.
    host = _upcaster_host(_upcaster())
    assert host.services == [COMPONENT_SERVICE, UPCASTER_SERVICE]
    channel = started(host)
    for name in ("", COMPONENT_SERVICE, UPCASTER_SERVICE):
        _wait_serving(channel, name)
    assert host.health_status(COMMAND_HANDLER_SERVICE) is None


def test_an_upcaster_sidecar_describes_its_rules_under_its_component(started):
    # Decision 14.155, upcasting.md §8: Describe answers the upcaster arm,
    # built by the host from the rules registered with it (never given by
    # business code), naming the component it is part of (not the
    # upcaster's own name: ANGZARR_REASON_UPCASTER_NOT_ITS_COMPONENT) under
    # the host's build version. A rule registered after add_upcaster is
    # described too: the coordinator routes only what is described.
    upcaster = _upcaster()
    host = _upcaster_host(upcaster)
    upcaster.rule("test.counter.v0.Reset", [_CURRENT], lambda any: any)
    channel = started(host)
    described = component_pb2_grpc.ComponentServiceStub(channel).Describe(
        component_pb2.DescribeRequest(), timeout=5
    )
    assert described == upcaster.descriptor("Counter", TEST_PROGRAM_VERSION)
    assert described.WhichOneof("kind") == "upcaster"
    assert [r.from_type for r in described.upcaster.rules] == [
        _LEGACY,
        "test.counter.v0.Reset",
    ]
    assert host.descriptor == described


def test_a_component_host_refuses_an_upcaster():
    # Decision 14.39: an upcaster is served by its own sidecar process,
    # never beside the component's business code.
    host = _counter_host().add_upcaster(_upcaster(), "counter")
    try:
        with pytest.raises(ConfigurationError) as refused:
            host.start("127.0.0.1:0")
        assert (refused.value.code, str(refused.value)) == (
            "ANGZARR_REASON_UPCASTER_WITH_COMPONENT",
            "ANGZARR_REASON_UPCASTER_WITH_COMPONENT component=counter",
        )
        assert refused.value.details == {"component": "counter"}
        assert host.address == ""
        assert host.health_status() is None
    finally:
        host.stop()


def test_an_upcaster_answers_each_page_upcast_keyed_by_its_sequence(started):
    # The coordinator splices the answer back by key (decision 14.96): over
    # gRPC the host answers what the rules make of each page.
    channel = started(_upcaster_host(_upcaster()))
    stub = upcaster_pb2_grpc.UpcasterServiceStub(channel)
    request = upcaster_pb2.UpcastRequest(
        aggregate="counter",
        pages=upcaster_pb2.UpcastPages(events=[_legacy_page(4), _legacy_page(9)]),
    )
    answer = stub.Upcast(request, timeout=5)
    assert [(p.sequence.sequence, p.payload) for p in answer.pages] == [
        (4, any_pb2.Any(type_url="/" + _CURRENT, value=bytes([4]))),
        (9, any_pb2.Any(type_url="/" + _CURRENT, value=bytes([9]))),
    ]


def _failed_upcast(started, error: Exception) -> grpc.RpcError:
    channel = started(_upcaster_host(_upcaster(_raising(error))))
    stub = upcaster_pb2_grpc.UpcasterServiceStub(channel)
    request = upcaster_pb2.UpcastRequest(
        aggregate="counter", pages=upcaster_pb2.UpcastPages(events=[_legacy_page(0)])
    )
    with pytest.raises(grpc.RpcError) as err:
        stub.Upcast(request, timeout=5)
    return err.value


def test_an_upcaster_coded_error_travels_as_its_key_and_args(started):
    error = CodedError("LEGACY_SHAPE", GrpcCode.FAILED_PRECONDITION, {"k": "v"})
    err = _failed_upcast(started, error)
    assert err.code() == grpc.StatusCode.FAILED_PRECONDITION
    # Decision 14.37: the status message IS the reason key.
    assert err.details() == "LEGACY_SHAPE"
    info = _error_info(err)
    assert (info.reason, dict(info.metadata)) == ("LEGACY_SHAPE", {"k": "v"})


def test_an_unexpected_exception_is_unhandled_caused_by_a_panic(started):
    # Decision 14.37: an escaped exception is
    # ANGZARR_REASON_UNHANDLED_HANDLER_ERROR with cause
    # ANGZARR_REASON_HANDLER_PANICKED; its text stays in the host's own log.
    err = _failed_upcast(started, RuntimeError("boom"))
    assert err.code() == grpc.StatusCode.INTERNAL
    assert err.details() == "ANGZARR_REASON_UNHANDLED_HANDLER_ERROR"
    info = _error_info(err)
    assert (info.reason, dict(info.metadata)) == (
        "ANGZARR_REASON_UNHANDLED_HANDLER_ERROR",
        {"cause": "ANGZARR_REASON_HANDLER_PANICKED"},
    )
    raw = dict(err.trailing_metadata())["grpc-status-details-bin"]
    assert b"boom" not in raw


def test_the_host_puts_no_catalog_text_on_the_wire():
    # English is display-only (decision 14.37, ER-4): the host renders
    # nothing from a catalog.
    import angzarr_client.host as host_module

    assert not hasattr(host_module, "render")
    assert not hasattr(host_module, "diagnostic")


# --- services, health and lifecycle ------------------------------------------


def test_services_are_the_component_then_its_kind_then_application_services():
    host = _counter_host()
    host.add_service(lambda s, server: None, object(), "app.ReportService")
    assert host.services == [
        COMPONENT_SERVICE,
        COMMAND_HANDLER_SERVICE,
        "app.ReportService",
    ]
    assert COMMAND_HANDLER_SERVICE == "io.angzarr.component.v1.CommandHandlerService"
    host.stop()


@pytest.mark.parametrize(
    ("kind", "service"),
    [
        ("aggregate", COMMAND_HANDLER_SERVICE),
        ("policy", POLICY_SERVICE),
        ("process_manager", PROCESS_MANAGER_SERVICE),
        ("projector", PROJECTOR_SERVICE),
    ],
)
def test_a_host_serves_its_one_component_kind(kind, service):
    host = ComponentHost(Router(), program_version=TEST_PROGRAM_VERSION)
    getattr(host, f"add_{kind}")(*described(_TABLES[kind]()))
    try:
        assert host.services == [COMPONENT_SERVICE, service]
    finally:
        host.stop()


_TABLES = {
    "aggregate": lambda: fx.counter_aggregate([]),
    "policy": lambda: fx.order_policy([]),
    "process_manager": lambda: fx.fulfillment_pm("", sends=True),
    "projector": lambda: fx.counter_projector("counter"),
}


@pytest.mark.parametrize("first", sorted(_TABLES))
@pytest.mark.parametrize("second", sorted(_TABLES))
def test_a_host_given_a_second_component_refuses_to_start(first, second):
    # C-0579: the second component is not hosted, and start() refuses,
    # naming both, before anything is served.
    host = ComponentHost(Router(), program_version=TEST_PROGRAM_VERSION)
    first_table, second_table = _TABLES[first](), _TABLES[second]()
    getattr(host, f"add_{first}")(*described(first_table))
    getattr(host, f"add_{second}")(*described(second_table))
    try:
        assert host.descriptor.name == first_table.name
        with pytest.raises(ConfigurationError) as exc:
            host.start("127.0.0.1:0")
        assert exc.value.code == "ANGZARR_REASON_DUPLICATE_COMPONENT"
        assert str(exc.value).startswith(
            "ANGZARR_REASON_DUPLICATE_COMPONENT registered="
        )
        assert exc.value.details == {
            "registered": first_table.name,
            "refused": second_table.name,
        }
        assert host.address == ""
        assert host.health_status() is None
    finally:
        host.stop()


def test_every_served_service_reports_serving_after_not_serving(started):
    host = _counter_host()
    channel = started(host)
    for name in ("", COMPONENT_SERVICE, COMMAND_HANDLER_SERVICE):
        _wait_serving(channel, name)
        history = host.health_history(name)
        assert history[0] == _NOT_SERVING and history[-1] == _SERVING
    assert host.health_status(POLICY_SERVICE) is None


def test_stop_reports_not_serving_and_refuses_new_calls():
    host = _counter_host()
    address = host.start("127.0.0.1:0")
    channel = grpc.insecure_channel(address)
    try:
        _wait_serving(channel)
        host.stop(grace=0)
        assert host.health_status("") == _NOT_SERVING
        assert host.health_status(COMMAND_HANDLER_SERVICE) == _NOT_SERVING
        assert host.wait(timeout=0)
        with pytest.raises(grpc.RpcError):
            command_handler_pb2_grpc.CommandHandlerServiceStub(channel).Handle(
                fx.increase_command(1), timeout=2
            )
        host.stop()  # idempotent
    finally:
        channel.close()


def test_an_owned_router_is_closed_on_stop():
    host = ComponentHost(program_version=TEST_PROGRAM_VERSION)
    host.add_aggregate(*described(fx.counter_aggregate([])))
    host.start("127.0.0.1:0")
    host.stop(grace=0)
    with pytest.raises(CodedError) as closed:
        host.router.dispatch_handle(fx.increase_command(1))
    assert closed.value.code == "ANGZARR_REASON_NO_HANDLERS_REGISTERED"


def test_a_borrowed_router_stays_open_after_stop():
    router = Router()
    host = ComponentHost(router, program_version=TEST_PROGRAM_VERSION)
    host.add_aggregate(*described(fx.counter_aggregate([])))
    host.start("127.0.0.1:0")
    host.stop(grace=0)
    try:
        answer = router.dispatch_handle(fx.increase_command(1))
        assert len(answer.accepted.events) == 1
    finally:
        router.close()


def test_stopping_an_unstarted_owning_host_closes_its_router():
    host = ComponentHost(program_version=TEST_PROGRAM_VERSION)
    host.stop()
    assert host.wait(timeout=0)
    with pytest.raises(CodedError) as closed:
        host.router.dispatch_handle(fx.increase_command(1))
    assert closed.value.code == "ANGZARR_REASON_NO_HANDLERS_REGISTERED"


def test_start_serves_an_upcaster_only_host_and_refuses_a_second_start():
    host = _upcaster_host(_upcaster())
    assert host.start("127.0.0.1:0")
    host.stop(grace=0)
    with pytest.raises(ConfigurationError) as refused:
        ComponentHost(Router()).start("127.0.0.1:0")
    assert (refused.value.code, str(refused.value)) == (
        "ANGZARR_REASON_NO_COMPONENTS_REGISTERED",
        "ANGZARR_REASON_NO_COMPONENTS_REGISTERED",
    )
    host = _counter_host()
    host.start("127.0.0.1:0")
    try:
        with pytest.raises(ConfigurationError, match="^HOST_ALREADY_STARTED$"):
            host.start("127.0.0.1:0")
    finally:
        host.stop(grace=0)


def test_a_failed_bind_leaves_the_host_restartable():
    host = _counter_host()
    with pytest.raises(Exception):  # noqa: B017 — grpc reports the bind failure
        host.start("256.0.0.1:1")
    address = host.start("127.0.0.1:0")
    host.stop(grace=0)
    assert address.startswith("127.0.0.1:")


def test_add_service_requires_a_service_name():
    with pytest.raises(ConfigurationError, match="^HOST_SERVICE_UNNAMED$"):
        _counter_host().add_service(lambda s, server: None, object(), "")


def test_start_uses_the_environment_transport(monkeypatch, tmp_path):
    monkeypatch.setenv("TRANSPORT_TYPE", "uds")
    monkeypatch.setenv("UDS_BASE_PATH", str(tmp_path))
    monkeypatch.setenv("SERVICE_NAME", "host")
    for var in ("DOMAIN", "SAGA_NAME", "PROJECTOR_NAME"):
        monkeypatch.delenv(var, raising=False)
    host = _counter_host()
    address = host.start()
    sock = tmp_path / "host.sock"
    try:
        assert address == f"unix:{sock}"
        assert sock.exists()
        channel = grpc.insecure_channel(address)
        answer = command_handler_pb2_grpc.CommandHandlerServiceStub(channel).Handle(
            fx.increase_command(1), timeout=5
        )
        channel.close()
        assert len(answer.accepted.events) == 1
    finally:
        host.stop(grace=0)
    assert not sock.exists()


def test_run_serves_until_sigterm():
    host = _counter_host()
    previous = signal.getsignal(signal.SIGTERM)

    def signal_once_serving():
        for _ in range(500):
            if host.address:
                os.kill(os.getpid(), signal.SIGTERM)
                return
            threading.Event().wait(0.01)

    sender = threading.Thread(target=signal_once_serving, daemon=True)
    sender.start()
    host.run("127.0.0.1:0", grace=0)
    sender.join(5)
    assert host.wait(timeout=0)
    assert host.health_status("") == _NOT_SERVING
    assert signal.getsignal(signal.SIGTERM) is previous


def test_grpc_status_code_maps_numbers_and_defaults_to_internal():
    assert grpc_status_code(3) == grpc.StatusCode.INVALID_ARGUMENT
    assert grpc_status_code(12) == grpc.StatusCode.UNIMPLEMENTED
    assert grpc_status_code(999) == grpc.StatusCode.INTERNAL


def test_the_client_offers_no_pass_through_upcaster():
    # Decision 14.39: a domain with no legacy shapes runs no sidecar at all.
    import angzarr_client
    import angzarr_client.host as host_module

    assert not hasattr(angzarr_client, "PassThroughUpcaster")
    assert not hasattr(host_module, "PassThroughUpcaster")
