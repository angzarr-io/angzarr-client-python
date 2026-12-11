"""Binds the handler-contract tier's ``policy_dispatch.feature`` to this
package's router, as angzarr-router-conformance's ``tests/policy.rs`` binds
it to Rust's.

Why it exists: a policy is handed one stream's book (decision 14.118) and
answers outputs of a root, a payload in its arm and the cause the router
names; an undeclared event answers nothing. The coordinator addresses,
stamps and checks the outputs, so the router must pass them through bare.
"""

from __future__ import annotations

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from angzarr_client.proto.io.angzarr.component.v1 import policy_pb2

from . import contract as fx

scenarios(str(fx.FIXTURE.parent / "policy_dispatch.feature"))


class World:
    def __init__(self) -> None:
        self.seen: list[int] = []
        self.answer: policy_pb2.ReactResponse | None = None

    def react(self, request) -> None:
        self.answer = fx.order_policy(self.seen).react(request)

    def outputs(self):
        assert self.answer is not None, "a trigger was dispatched"
        return list(self.answer.outputs)


@pytest.fixture
def world() -> World:
    return World()


@given(parsers.re(r'an order policy delivering to "(?P<target>[^"]*)"'))
def _order_policy(world, target):
    pass


@when(
    parsers.re(
        r"React is handed a book holding only an Increased event at sequence (?P<at>\d+)"
    )
)
def _react_handed(world, at):
    world.react(fx.policy_event_source("test.counter.Increased", int(at)))


@when(parsers.re(r"an Increased event at sequence (?P<at>\d+) is dispatched"))
def _increased_at(world, at):
    world.react(fx.policy_event_source("test.counter.Increased", int(at)))


@when("a Reserve event is dispatched")
def _reserve_event(world):
    world.react(fx.policy_event_source("test.counter.Reserve", 0))


@then(
    parsers.re(
        r"the policy emits one output, a Reserve in the command arm with the root business code named, naming sequence (?P<cause>\d+) as its cause"
    )
)
def _emits_one_reserve(world, cause):
    outputs = world.outputs()
    assert len(outputs) == 1, "exactly one output"
    output = outputs[0]
    assert output.root.value == fx.root_of(fx.RESERVE_ROOT)
    assert output.WhichOneof("body") == "command"
    assert fx.type_name(output.command) == "test.counter.Reserve"
    assert output.cause == fx.seq(int(cause))


@then("the output carries no aggregate, no edition, no command id and no correlation")
def _no_coordinator_fields(world):
    # An Output is a root, a payload in its arm and its cause (decision
    # 14.78): it has no field to carry anything else in.
    fields = {f.name for f in world.outputs()[0].DESCRIPTOR.fields}
    assert fields == {"root", "command", "fact", "cause"}


@then(parsers.re(r"the policy handler saw source sequence (?P<at>\d+)"))
def _handler_saw(world, at):
    assert world.seen == [int(at)]


@then("the policy emits no commands")
def _emits_nothing(world):
    assert world.outputs() == []
