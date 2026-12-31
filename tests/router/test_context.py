"""Binds the handler-contract tier's ``context.feature`` to this package's
router, as angzarr-router-conformance's ``tests/context.rs`` binds it to
Rust's.

Why it exists: every handler reads the context the coordinator delivered (an
applier's sequences, a handler's cover, a policy's and a projector's whole
event metadata). A router that withheld or invented any of it would pass
the counter's scenarios and still mislead business code.
"""

from __future__ import annotations

import re

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from angzarr_client.router import CodedError, GrpcCode

from . import contract as fx
from .gen import counter_pb2

scenarios(str(fx.FIXTURE.parent / "context.feature"))

_QUOTED = re.compile(r'"([^"]*)"')


class World:
    def __init__(self) -> None:
        self.covers: list = []
        self.applied: list[int] = []
        self.pages: list = []
        self.read: list = []

    def ledger(self):
        return fx.ledger_aggregate(self.covers, self.applied)


@pytest.fixture
def world() -> World:
    return World()


def _metadata(text: str):
    """``recorded by command "c" in correlation "r" from fact "f" under
    program version "v" at second N`` as an EventMeta."""
    command, correlation, fact, version = _QUOTED.findall(text)
    second = int(text.rsplit(" ", 1)[-1])
    return fx.full_meta(command, correlation, fact, version, second)


@given("a ledger aggregate")
def _ledger(world):
    pass


@given(parsers.re(r'an order policy delivering to "(?P<target>[^"]*)"'))
def _order_policy(world, target):
    pass


@given("a tracking projector")
def _tracking(world):
    pass


@when(
    parsers.re(
        r'an IncreaseBy command for ledger root "(?P<label>[^"]*)" is dispatched over Increased events at sequences (?P<a>\d+) and (?P<b>\d+)'
    )
)
def _ledger_over(world, label, a, b):
    fx.dispatch(world.ledger(), fx.ledger_command(label, [int(a), int(b)]))


@when(
    parsers.re(
        r'an IncreaseBy command for ledger root "(?P<label>[^"]*)" is dispatched'
    )
)
def _ledger_command(world, label):
    fx.dispatch(world.ledger(), fx.ledger_command(label))


@when(
    parsers.re(
        r'Increased events of counter root "(?P<label>[^"]*)" at sequences (?P<a>\d+) and (?P<b>\d+) are projected'
    )
)
def _projected(world, label, a, b):
    projector = fx.tracking_projector(world.pages)
    fx.dispatch(projector, fx.tracked_book(label, [int(a), int(b)]))


@when(
    parsers.re(
        r'an Increased event of counter root "(?P<label>[^"]*)" at sequence (?P<at>\d+) is dispatched, (?P<meta>recorded by .*)'
    )
)
def _policy_metadata(world, label, at, meta):
    event = fx.metadata_event(label, int(at), _metadata(meta))
    fx.dispatch(fx.metadata_policy(world.read), fx.react_parts(*event))


@when(
    parsers.re(
        r'an Increased event of counter root "(?P<label>[^"]*)" at sequence (?P<at>\d+) is projected, (?P<meta>recorded by .*)'
    )
)
def _projector_metadata(world, label, at, meta):
    event = fx.metadata_event(label, int(at), _metadata(meta))
    fx.dispatch(fx.metadata_projector(world.read), fx.project_parts(*event))


@then(
    parsers.re(
        r"the ledger applied Increased events at sequences (?P<a>\d+) and (?P<b>\d+), then its emitted event at (?P<c>\d+)"
    )
)
def _applied(world, a, b, c):
    # The router folds the command's own event too, at the sequence it
    # will be given, for the state it answers with.
    assert world.applied == [int(a), int(b), int(c)]


@then(parsers.re(r'the ledger handler saw root "(?P<label>[^"]*)"'))
def _ledger_saw(world, label):
    assert len(world.covers) == 1, "the handler ran once"
    assert world.covers[0].root.value == fx.root_of(label)


@then(
    parsers.re(
        r'the projector saw root "(?P<label>[^"]*)" at sequences (?P<a>\d+) and (?P<b>\d+)'
    )
)
def _projector_saw(world, label, a, b):
    root = fx.root_of(label)
    assert world.pages == [(root, int(a)), (root, int(b))]


@then(
    parsers.re(
        r'the (?:policy handler|projector) saw root "(?P<label>[^"]*)" at sequence (?P<at>\d+), (?P<meta>recorded by .*)'
    )
)
def _saw_metadata(world, label, at, meta):
    assert world.read == [(fx.root_of(label), int(at), _metadata(meta))]


@pytest.mark.parametrize("prior", [0, 3])
def test_a_fact_is_recorded_over_the_state_its_history_folds_to(world, prior):
    answer = fx.dispatch(world.ledger(), fx.ledger_fact("Increased", prior))
    recorded, flag = answer.accepted.events
    assert fx.type_name(recorded) == "test.counter.Increased"
    assert counter_pb2.CounterState.FromString(flag.value).count == prior + 1


def test_a_fact_no_handler_takes_is_a_bug_of_the_component(world):
    # Never a refusal: what it tells has happened.
    with pytest.raises(CodedError) as failed:
        fx.dispatch(world.ledger(), fx.ledger_fact("Reserve", 0))
    assert failed.value.code == "ANGZARR_REASON_NO_FACT_HANDLER"
    assert failed.value.grpc == GrpcCode.INTERNAL
