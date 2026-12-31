"""Binds the handler-contract tier's ``handling.feature`` to this package's
router, as angzarr-router-conformance's ``tests/handling.rs`` binds it to
Rust's: the order aggregate and the order-fulfillment policy, built by hand
over the tier's orders.v1 fixture messages (tests/router/contract.py), on the
component contract's messages. What the router does that the tier does not state
is in test_order.py.

Why it exists: what the router does around business code is the same in
every router: one component to a process, a failure as a key and its args,
never English, and when the input was accepted.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest
from google.protobuf import timestamp_pb2
from pytest_bdd import given, parsers, scenarios, then, when

from angzarr import describe
from angzarr.router import (
    AggregateDispatch,
    CodedError,
    GrpcCode,
    PolicyDispatch,
    ProjectorDispatch,
    Rebuilder,
    Router,
)

from . import contract as fx
from .gen import order_pb2

scenarios(str(fx.FIXTURE.parent / "handling.feature"))

_QUOTED = re.compile(r'"([^"]*)"')


def _quoted(text: str) -> list[str]:
    return _QUOTED.findall(text)


class World:
    """One scenario: the order aggregate's behaviour, what business code saw,
    and the answer (or coded error) of the call."""

    def __init__(self) -> None:
        self.behaviour = fx.OrderBehaviour()
        self.seen: list[fx.OrderObserved] = []
        self.recorded_at: timestamp_pb2.Timestamp | None = None
        # The answer, or the error the call failed with.
        self.answer = None
        self.err: CodedError | None = None
        self.router: Router | None = None

    def order(self) -> AggregateDispatch:
        return fx.order_aggregate(self.behaviour, self.seen)

    def attempt(self, run) -> None:
        try:
            self.answer, self.err = run(), None
        except CodedError as exc:
            self.answer, self.err = None, exc

    def dispatch(self, parts) -> None:
        self.attempt(lambda: fx.dispatch(self.order(), parts))

    def the_error(self) -> CodedError:
        """The error the scenario's call failed with."""
        assert self.err is not None, f"answered, not refused: {self.answer}"
        return self.err

    def observed(self) -> fx.OrderObserved:
        assert self.seen, "business code ran"
        return self.seen[-1]


@pytest.fixture
def world() -> World:
    return World()


def _status_name(code: int) -> str:
    return GrpcCode(code).name


def _failure(text: str) -> fx.Fails:
    """A failure as a scenario names it, after "business code for X "."""
    code_match = re.search(r"code (\w+)", text)
    arg_match = re.search(r'and arg (\w+) "([^"]*)"', text)
    args = ((arg_match.group(1), arg_match.group(2)),) if arg_match else ()
    if text.startswith("fails with a retryable bug under "):
        status = text.removeprefix("fails with a retryable bug under ").split(",")[0]
        return fx.Fails(
            "retryable",
            code=code_match.group(1),
            args=args,
            status=GrpcCode[status],
        )
    if text.startswith("fails with code "):
        return fx.Fails("bug", code=code_match.group(1), args=args)
    raise AssertionError(f"no failure {text}")


@given(parsers.re(r'an "order" business binary built as version "(?P<version>[^"]*)"'))
def _order_binary(world, version):
    world.behaviour.program_version = version


# --- registration (C-0580) -----------------------------------------------------


@given('the "order" business binary has its "order" aggregate registered')
def _order_registered(world):
    world.router = Router()
    world.router.register_aggregate(world.order())


def _second(kind: str, name: str):
    if kind == "aggregate":
        return AggregateDispatch(name, name, Rebuilder(order_pb2.OrderState))
    if kind == "policy":
        return PolicyDispatch(name)
    return ProjectorDispatch(name, lambda: None)


@when(
    parsers.re(
        r'an? (?P<kind>aggregate|policy|projector) component "(?P<name>[^"]*)" is registered in the same business process'
    )
)
def _second_registered(world, kind, name):
    register = {
        "aggregate": world.router.register_aggregate,
        "policy": world.router.register_policy,
        "projector": world.router.register_projector,
    }[kind]
    world.attempt(lambda: register(_second(kind, name)))


@then(parsers.re(r"the registration is refused INTERNAL with reason (?P<reason>\w+)"))
def _registration_refused(world, reason):
    err = world.the_error()
    assert err.code == reason
    assert err.grpc == GrpcCode.INTERNAL


@then('the business process describes only the "order" aggregate')
def _describes_only_order(world):
    described = describe(world.router.component)
    assert described.name == "order"
    assert described.WhichOneof("kind") == "aggregate"


# --- the state on every answer (C-0570) ------------------------------------------


# --- inputs ----------------------------------------------------------------------


@when(parsers.re(r'(?P<name>\w+) "(?P<item>[^"]*)" is handled over no prior events'))
def _handled(world, name, item):
    world.dispatch(fx.order_command(name, item, at=world.recorded_at))


@when(
    parsers.re(
        r'a fact (?P<name>\w+) "(?P<item>[^"]*)" is recorded over no prior events'
    )
)
def _fact_recorded(world, name, item):
    world.dispatch(fx.order_fact(name, item, at=world.recorded_at))


# --- answers: a business answer is OK, a status no business answer (14.124) ------


@given(parsers.re(r"business code for AddItem (?P<fails>fails with .*)"))
def _add_item_fails(world, fails):
    world.behaviour.fails = _failure(fails)


# --- typed refusals (decisions 14.82, 14.124) ---------------------------------------


@then(
    parsers.re(
        r"(?:the command|it) is refused (?P<status>\w+) with reason (?P<reason>\w+), which is also its status message"
    )
)
def _refused_with_reason(world, status, reason):
    err = world.the_error()
    assert err.code == reason, f"the reason key ({err})"
    assert _status_name(err.grpc) == status, "the gRPC status"
    assert err.status().message == reason, "the status message IS the key"


def _expected_metadata(text: str) -> list[tuple[str, str | None]]:
    """``name "value"`` and bare ``name`` (present, any value) pairs."""
    pairs = []
    for part in text.split(" and "):
        name, _, value = part.strip().partition(" ")
        pairs.append((name, value.strip().strip('"') if value else None))
    return pairs


@then(parsers.re(r"the refusal's error info carries (?P<metadata>.+)"))
def _error_info(world, metadata):
    if metadata.startswith("registered "):
        registered, refused = _quoted(metadata)
        err = world.the_error()
        assert err.extras.get("registered") == registered
        assert err.extras.get("refused") == refused
        return
    err = world.the_error()
    extras = err.extras
    if metadata == "no other metadata":
        assert extras == {}, extras
    else:
        for name, value in _expected_metadata(metadata):
            if value is None:
                assert extras.get(name), f"error info carries {name} ({extras})"
            else:
                assert extras.get(name) == value, f"error info {name} ({extras})"


@then(parsers.re(r'no part of the answer carries the text "(?P<text>[^"]*)"'))
def _no_text(world, text):
    err = world.the_error()
    status = err.status()
    shown = [
        status.message,
        str(err),
        repr(err),
        str(status),
        status.SerializeToString().decode("latin-1"),
    ]
    for part in shown:
        assert text not in part, f"{text!r} crossed: {part}"


# --- C-0670's conditions -------------------------------------------------------------


def _items(n: int) -> list[tuple[str, str]]:
    return [("ItemAdded", f"item-{i}") for i in range(n)]


@when(parsers.re(r"the state fold fails on a persisted event at sequence (?P<at>\d+)"))
def _fold_persisted(world, at):
    history = [*_items(int(at)), ("ItemAdded", fx.ROTTEN)]
    world.dispatch(fx.order_command("AddItem", "apple", history))


def _rotten(message: str, at: str) -> list:
    """The command or the fact whose event at sequence ``at`` is the one the
    order's fold cannot take."""
    if message == "command":
        return fx.order_command("AddItem", fx.ROTTEN, _items(int(at)))
    return fx.order_fact("RecordItemDelivery", fx.ROTTEN, _items(int(at)))


@when(
    parsers.re(
        r"the state fold (?P<how>fails|crashes) on an event the (?P<message>command|fact) emitted at sequence (?P<at>\d+)"
    )
)
def _fold_emitted(world, how, message, at):
    world.behaviour.fold_crashes = how == "crashes"
    world.dispatch(_rotten(message, at))


@when(parsers.re(r'a command of type "(?P<url>[^"]*)" arrives'))
def _command_of_type(world, url):
    parts = fx.order_command("AddItem", "x")
    fx.input_book(parts).page.payload.type_url = url
    world.dispatch(parts)


@when(parsers.re(r'a fact of type "(?P<url>[^"]*)" arrives'))
def _fact_of_type(world, url):
    parts = fx.order_fact("RecordItemDelivery", "x")
    fx.input_book(parts).page.payload.type_url = url
    world.dispatch(parts)


@when("a fact RecordItemDelivery arrives whose payload does not decode")
def _undecodable_fact(world):
    parts = fx.order_fact("RecordItemDelivery", "x")
    fx.input_book(parts).page.payload.value = b"\xff\xff\xff"
    world.dispatch(parts)


@when(
    "a policy written by hand with no refusal callback is given a refusal of a ReserveStock it sent"
)
def _no_refusal_callback(world):
    router = Router()
    router.register_policy(PolicyDispatch("order-fulfillment"))
    refused = fx.refused_reserve(order_pb2.StockShort(item="apple"))
    world.attempt(lambda: router.dispatch_handle_refusal(refused))


@when('a policy is dispatched to the business process hosting the "order" aggregate')
def _policy_to_aggregate(world):
    router = Router()
    router.register_aggregate(world.order())
    book = fx.order_placed_book([0])
    parts = fx.react_parts(book.cover, book.pages)
    world.attempt(lambda: fx.dispatch(router, parts))


@when('the router is built with the "order" aggregate and then a "payment" aggregate')
def _two_components(world):
    def build():
        router = Router()
        router.register_aggregate(world.order())
        router.register_aggregate(
            AggregateDispatch("payment", "payment", Rebuilder(order_pb2.OrderState))
        )

    world.attempt(build)


# --- Emit (decision 14.104) --------------------------------------------------------


# --- folding what it is given (C-0688; decision 14.40) -------------------------------


# --- policies: React and HandleRefusal ------------------------------------------------


# --- recorded_at (C-0671; decision 14.37) -----------------------------------------------


def _timestamp(text: str) -> timestamp_pb2.Timestamp:
    stamp = timestamp_pb2.Timestamp()
    stamp.FromJsonString(text)
    return stamp


@given(parsers.re(r'the delivery says its input was accepted at "(?P<at>[^"]*)"'))
def _accepted_at(world, at):
    world.recorded_at = _timestamp(at)


@then(parsers.re(r'business code read "(?P<at>[^"]*)" as when its input was accepted'))
def _read_accepted_at(world, at):
    assert world.observed().recorded_at == datetime.fromisoformat(at)


@then("business code read no clock of its own for it")
def _read_no_clock(world):
    # The order fixtures read no clock: what business code read is the
    # delivery's acceptance time, exactly.
    accepted = world.recorded_at.ToDatetime(tzinfo=UTC)
    assert world.observed().recorded_at == accepted
