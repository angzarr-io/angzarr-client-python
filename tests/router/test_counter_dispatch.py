"""Binds the handler-contract tier's ``counter_dispatch.feature`` (the
router's complete contract, decision 14.42) to this package's router, as
angzarr-router-conformance's ``tests/cucumber.rs`` binds it to Rust's.

Why it exists: every router must answer the CounterAggregate's deliveries
identically (fold, emit payloads only, refuse typed, fail coded). The steps
play the coordinator: they build each HandleRequest from the tier's txtpb
skeletons, setting the scenario's data by field, and read the answer or the
coded error.
"""

from __future__ import annotations

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from angzarr_client.router import CodedError, GrpcCode

from . import contract as fx
from .gen import counter_pb2

scenarios(str(fx.FIXTURE.parent / "counter_dispatch.feature"))


class World:
    def __init__(self) -> None:
        self.prior = None
        self.observed: list[fx.Observed] = []
        self.answer = None
        self.err: CodedError | None = None

    def dispatch(self, request) -> None:
        if self.prior is not None:
            request.history.CopyFrom(self.prior)
        counter = fx.counter_aggregate(self.observed)
        try:
            self.answer, self.err = counter.handle(request), None
        except CodedError as exc:
            self.answer, self.err = None, exc

    def accepted(self):
        assert self.err is None, f"refused: {self.err}"
        accepted = fx.accepted_of(self.answer)
        assert accepted is not None, f"not accepted: {self.answer}"
        return accepted

    def error(self) -> CodedError:
        assert self.err is not None, f"answered, not refused: {self.answer}"
        return self.err

    def last(self) -> fx.Observed:
        assert self.observed, "the handler recorded no observation"
        return self.observed[-1]


@pytest.fixture
def world() -> World:
    return World()


@given("a new counter")
def _new_counter(world):
    world.prior = None


@given(parsers.re(r"a counter that has already recorded (?P<n>\d+) increases?"))
def _prior(world, n):
    world.prior = fx.prior_history(int(n))


@given(
    parsers.re(
        r'a counter that has already recorded (?P<n>\d+) increases under the "(?P<prefix>[^"]*)" type-URL prefix'
    )
)
def _prior_prefixed(world, n, prefix):
    # The history alone is wanted: carried in a request to be rewritten.
    request = fx.increase_command(1)
    request.history.CopyFrom(fx.prior_history(int(n)))
    world.prior = fx.with_type_url_prefix(request, prefix).history


@given("a counter whose history holds a corrupt event")
def _corrupt(world):
    world.prior = fx.corrupt_prior_history()


@given(
    parsers.re(
        r"a counter delivered a starting state of (?P<count>\d+) at sequence (?P<at>\d+) and one Increased event at sequence (?P<event_at>\d+)"
    )
)
def _starting_state(world, count, at, event_at):
    world.prior = fx.starting_state_history(int(count), int(at), int(event_at))


@when(parsers.re(r"the operator increases the counter by (?P<n>\d+)"))
def _increase(world, n):
    world.dispatch(fx.increase_command(int(n)))


@when(
    parsers.re(
        r'the operator increases the counter by (?P<n>\d+) under the "(?P<prefix>[^"]*)" type-URL prefix'
    )
)
def _increase_prefixed(world, n, prefix):
    world.dispatch(fx.with_type_url_prefix(fx.increase_command(int(n)), prefix))


@when("the operator triggers a hard failure")
def _hard_failure(world):
    world.dispatch(fx.failhard_command())


@when("an unhandled command is dispatched")
def _unhandled(world):
    world.dispatch(fx.unhandled_command())


@then(parsers.re(r"(?P<n>\d+) increases are recorded"))
def _recorded(world, n):
    assert len(world.accepted().events) == int(n)


@then(
    "the answer's events are Increased payloads alone, with no sequence, cover or metadata"
)
def _payloads_alone(world):
    # Accepted.events are Anys: there is no sequence, cover or metadata to
    # stamp (decision 14.78).
    for event in world.accepted().events:
        assert fx.type_name(event) == "test.counter.Increased"


@then(
    parsers.re(
        r"the answer is refused, carrying the ValueNotPositive with n (?P<n>\d+)"
    )
)
def _refused_carrying(world, n):
    assert world.err is None, f"failed, not refused: {world.err}"
    typed = fx.refused_of(world.answer)
    assert typed is not None, f"not refused: {world.answer}"
    assert fx.type_name(typed) == "test.counter.ValueNotPositive"
    assert counter_pb2.ValueNotPositive.FromString(typed.value).n == int(n)


@then(parsers.re(r"the command fails (?P<internal>INTERNAL )?with (?P<code>[A-Z_]+)"))
def _fails_with(world, internal, code):
    err = world.error()
    assert err.code == code
    if internal:
        assert err.grpc == GrpcCode.INTERNAL


@then(
    parsers.re(
        r"the handler saw (?P<no>no )?prior history, at next sequence (?P<next>\d+)"
    )
)
def _saw_history(world, no, next):
    seen = world.last()
    assert seen.had_prior_events is (not no)
    assert seen.next_sequence == int(next)


@then(
    parsers.re(
        r"the handler saw a counter of (?P<count>\d+), at next sequence (?P<next>\d+)"
    )
)
def _saw_count(world, count, next):
    seen = world.last()
    assert seen.count == int(count), "the starting state + every page given"
    assert seen.next_sequence == int(next)
    assert seen.had_prior_events, "a snapshot implies had_prior_events"


@then("no events are recorded")
def _no_events(world):
    assert world.err is None, f"failed: {world.err}"
    assert fx.accepted_of(world.answer) is None, "a refusal answers no events"


@then(parsers.re(r'the refusal is INTERNAL naming the type URL "(?P<url>[^"]*)"'))
def _refusal_names(world, url):
    err = world.error()
    assert err.grpc == GrpcCode.INTERNAL
    assert err.extras.get("type_url") == url
    assert err.status().message == err.code, "the status message is the key"
