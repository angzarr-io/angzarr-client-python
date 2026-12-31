"""Registration: the business binary's build version, given once to the
host, which stamps it on the one component it hosts, so every answer
carries it (decisions 14.1, 14.5, 14.10; handling.feature C-0533, C-0962).

Why it exists: the coordinator pulls the component's description and judges
it (decision 14.42). The host answers ``ComponentService.Describe`` with
the descriptor given with the component, unchanged, and checks nothing
itself, so a descriptor the coordinator would refuse is still served as
given.
"""

from __future__ import annotations

import pytest

from angzarr_client import ComponentHost, describe
from angzarr_client.host import COMPONENT_SERVICE
from angzarr_client.proto.io.angzarr.component.v1 import (
    command_handler_pb2_grpc,
    component_pb2,
    component_pb2_grpc,
    process_manager_pb2_grpc,
)
from angzarr_client.proto.io.angzarr.v1 import types_pb2
from angzarr_client.router import Router

from . import contract as fx
from .contract import described
from .test_host import started  # noqa: F401 - the fixture

# What a versionator-emitted ``_version.__version__`` holds for a build.
BUILD_VERSION = "1.4.2+build.7"


def _tables():
    return {
        "aggregate": fx.counter_aggregate([]),
        "policy": fx.order_policy([]),
        "process_manager": fx.fulfillment_pm("", sends=False),
        "projector": fx.counter_projector("counter"),
    }


def _aggregate_host(**kwargs) -> ComponentHost:
    host = ComponentHost(Router(), **kwargs)
    host.add_aggregate(*described(fx.counter_aggregate([]), host.program_version))
    return host


def _describe(channel):
    stub = component_pb2_grpc.ComponentServiceStub(channel)
    return stub.Describe(component_pb2.DescribeRequest(), timeout=5)


def test_c0533_every_answer_reports_the_build_version(started):  # noqa: F811
    channel = started(_aggregate_host(program_version=BUILD_VERSION))
    stub = command_handler_pb2_grpc.CommandHandlerServiceStub(channel)
    answer = stub.Handle(fx.increase_command(1), timeout=5)
    assert answer.rules_version == BUILD_VERSION


def test_c0962_a_process_managers_answer_reports_its_build_version(
    started,  # noqa: F811
):
    host = ComponentHost(Router(), program_version=BUILD_VERSION)
    host.add_process_manager(*described(fx.fulfillment_pm("", sends=False)))
    stub = process_manager_pb2_grpc.ProcessManagerServiceStub(started(host))
    answer = stub.React(fx.order_placed_delivery([0]), timeout=5)
    assert answer.rules_version == BUILD_VERSION


def test_describe_answers_the_given_descriptor_unchanged(started):  # noqa: F811
    # Decision 14.42: the descriptor is generated (or given); the business
    # process answers Describe with it unchanged and checks nothing, so
    # even one naming another component and version stands.
    given = describe(fx.counter_aggregate([]), program_version="0.0.1")
    given.name = "someone-else"
    host = ComponentHost(Router(), program_version=BUILD_VERSION)
    host.add_aggregate(fx.counter_aggregate([]), given)
    assert host.descriptor is given
    assert _describe(started(host)) == given


@pytest.mark.parametrize(
    "kind", ["aggregate", "policy", "process_manager", "projector"]
)
def test_a_component_is_registered_with_its_descriptor(kind):
    with pytest.raises(TypeError):
        getattr(ComponentHost(Router()), f"add_{kind}")(_tables()[kind])


@pytest.mark.parametrize(
    "kind", ["aggregate", "policy", "process_manager", "projector"]
)
def test_a_component_of_each_kind_is_registered_as_described(kind):
    table = _tables()[kind]
    host = ComponentHost(Router(), program_version=BUILD_VERSION)
    descriptor = describe(table, program_version=BUILD_VERSION)
    getattr(host, f"add_{kind}")(table, descriptor)
    try:
        assert host.descriptor is descriptor
    finally:
        host.stop()


def test_a_host_with_no_component_has_no_descriptor():
    assert ComponentHost(Router()).descriptor is None


def test_component_service_is_served_first():
    host = _aggregate_host(program_version=BUILD_VERSION)
    try:
        assert host.services[0] == COMPONENT_SERVICE
    finally:
        host.stop()


def test_a_table_with_its_own_version_keeps_it(started):  # noqa: F811
    host = ComponentHost(Router(), program_version=BUILD_VERSION)
    table = fx.counter_aggregate([]).with_program_version("9.9.9")
    host.add_aggregate(*described(table, "9.9.9"))
    stub = command_handler_pb2_grpc.CommandHandlerServiceStub(started(host))
    assert stub.Handle(fx.increase_command(1), timeout=5).rules_version == "9.9.9"


def test_a_table_without_a_version_takes_the_hosts():
    table = fx.counter_aggregate([])
    host = ComponentHost(Router(), program_version=BUILD_VERSION)
    host.add_aggregate(table, types_pb2.ComponentDescriptor(name="counter"))
    try:
        assert table.program_version == BUILD_VERSION
    finally:
        host.stop()
