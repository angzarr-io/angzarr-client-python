"""Binds the handler-contract tier's ``context.feature`` to this package's
router, as angzarr-router-conformance's ``tests/context.rs`` binds it to
Rust's.

Why it exists: facts are recorded (and flagged) or refused by type alone,
and every handler reads the context the coordinator delivered (an
applier's sequences, a handler's cover, a policy's and a projector's whole
event metadata). A router that withheld or invented any of it would pass
the counter's scenarios and still mislead business code.
"""

from __future__ import annotations

import re

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from angzarr_client.proto.io.angzarr.component.v1 import policy_pb2, projector_pb2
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
        self.fact = None
        self.fact_err: CodedError | None = None

    def ledger(self):
        return fx.ledger_aggregate(self.covers, self.applied)


@pytest.fixture
def world() -> World:
    return World()


def _metadata(text: str):
    """``recorded by command "c" in correlation "r" from fact "f" under
    rules version "v" at second N`` as an EventMeta."""
    command, correlation, fact, rules = _QUOTED.findall(text)
    second = int(text.rsplit(" ", 1)[-1])
    return fx.full_meta(command, correlation, fact, rules, second)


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
        r"an? (?P<fact>\w+) fact is recorded over (?P<prior>\d+|no) prior (?:Increased )?events"
    )
)
def _fact_recorded(world, fact, prior):
    count = 0 if prior == "no" else int(prior)
    try:
        world.fact = world.ledger().record(fx.ledger_fact(fact, count))
    except CodedError as exc:
        world.fact_err = exc


@when(
    parsers.re(
        r'an IncreaseBy command for ledger root "(?P<label>[^"]*)" is dispatched over Increased events at sequences (?P<a>\d+) and (?P<b>\d+)'
    )
)
def _ledger_over(world, label, a, b):
    world.ledger().handle(fx.ledger_command(label, [int(a), int(b)]))


@when(
    parsers.re(
        r'an IncreaseBy command for ledger root "(?P<label>[^"]*)" is dispatched'
    )
)
def _ledger_command(world, label):
    world.ledger().handle(fx.ledger_command(label))


@when(
    parsers.re(
        r'Increased events of counter root "(?P<label>[^"]*)" at sequences (?P<a>\d+) and (?P<b>\d+) are projected'
    )
)
def _projected(world, label, a, b):
    fx.tracking_projector(world.pages).project(fx.tracked_book(label, [int(a), int(b)]))


@when(
    parsers.re(
        r'an Increased event of counter root "(?P<label>[^"]*)" at sequence (?P<at>\d+) is dispatched, (?P<meta>recorded by .*)'
    )
)
def _policy_metadata(world, label, at, meta):
    book = fx.metadata_book(label, int(at), _metadata(meta))
    fx.metadata_policy(world.read).react(policy_pb2.ReactRequest(events=book))


@when(
    parsers.re(
        r'an Increased event of counter root "(?P<label>[^"]*)" at sequence (?P<at>\d+) is projected, (?P<meta>recorded by .*)'
    )
)
def _projector_metadata(world, label, at, meta):
    book = fx.metadata_book(label, int(at), _metadata(meta))
    fx.metadata_projector(world.read).project(projector_pb2.ProjectRequest(events=book))


@then(
    parsers.re(
        r"the ledger applied Increased events at sequences (?P<a>\d+) and (?P<b>\d+), then its emitted event at (?P<c>\d+)"
    )
)
def _applied(world, a, b, c):
    # The router folds the command's own event too, at the sequence it
    # will be given, for the state it answers with.
    assert world.applied == [int(a), int(b), int(c)]


@then(
    parsers.re(r"the Increased fact is recorded, flagged by the count (?P<count>\d+)")
)
def _recorded_flagged(world, count):
    assert world.fact_err is None, f"refused: {world.fact_err}"
    recorded = []
    for event in world.fact.accepted.events:
        name = fx.type_name(event)
        flagged = (
            counter_pb2.CounterState.FromString(event.value).count
            if name == "test.counter.CounterState"
            else None
        )
        recorded.append((name, flagged))
    assert recorded == [
        ("test.counter.Increased", None),
        ("test.counter.CounterState", int(count)),
    ]


@then(parsers.re(r"the fact is refused with (?P<code>[A-Z_]+) as INTERNAL"))
def _fact_refused(world, code):
    assert world.fact_err is not None, f"recorded: {world.fact}"
    assert world.fact_err.code == code
    assert world.fact_err.grpc == GrpcCode.INTERNAL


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
