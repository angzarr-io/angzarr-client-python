"""Binds the handler-contract tier's ``handling.feature`` to this package's
router, as angzarr-router-conformance's ``tests/handling.rs`` binds it to
Rust's: the order aggregate, the fulfillment process manager and the
order-fulfillment policy, built by hand over the tier's orders.v1 fixture
messages (tests/router/contract.py), on the component contract's messages.

Why it exists: what the router does around business code is the same in
every router. That covers the version on every answer; the state after
the delivery; the handler picked by type. A business answer is OK and a
failure is a coded status, never English. A command's or fact's Emit is
one decision. A policy's and a process manager's outputs name their cause.
"""

from __future__ import annotations

import re

import pytest
from google.protobuf import timestamp_pb2
from pytest_bdd import given, parsers, scenarios, then, when

from angzarr_client import describe
from angzarr_client.proto.io.angzarr.component.v1 import (
    command_handler_pb2 as handler_pb2,
)
from angzarr_client.proto.io.angzarr.component.v1 import policy_pb2
from angzarr_client.proto.io.angzarr.v1 import types_pb2
from angzarr_client.router import (
    AggregateDispatch,
    Bug,
    CodedError,
    CommandContext,
    Emit,
    GrpcCode,
    NotIdempotent,
    PolicyDispatch,
    ProcessManagerDispatch,
    ProjectorDispatch,
    Rebuilder,
    Router,
    command,
    fact,
    pack,
)

from . import contract as fx
from .gen import order_pb2

scenarios(str(fx.FIXTURE.parent / "handling.feature"))

_QUOTED = re.compile(r'"([^"]*)"')

# The sequence of "that OrderPlaced event": the one book React is handed.
THAT_EVENT = 1


def _quoted(text: str) -> list[str]:
    return _QUOTED.findall(text)


class World:
    """One scenario: the order aggregate's behaviour, what business code saw,
    and the answer (or coded error) of each kind of call."""

    def __init__(self) -> None:
        self.behaviour = fx.OrderBehaviour()
        self.seen: list[fx.OrderObserved] = []
        self.pm_version = ""
        self.pm_sends = False
        self.snapshot: types_pb2.Snapshot | None = None
        self.delivery_pages: list[types_pb2.EventPage] = []
        self.recorded_at: timestamp_pb2.Timestamp | None = None
        # A Handle or Record answer, or the error it failed with.
        self.answer = None
        self.err: CodedError | None = None
        self.handled = False
        self.pm_answer = None
        self.policy: tuple[str, str, str] | None = None
        self.policy_outputs: list = []
        self.react_answer = None
        self.react_err: CodedError | None = None
        self.callback = False
        self.translated: list = []
        self.translate_answer = None
        self.translate_err: CodedError | None = None
        self.translated_called = False
        self.router: Router | None = None
        self.second_err: CodedError | None = None
        # One of C-0670's conditions: None until one ran, then (refused?, err).
        self.outcome: CodedError | None = None
        self.outcome_ran = False
        self.step_kind: str | None = None
        self.step_check: NotIdempotent | None = None
        self.step_checked = False

    def order(self) -> AggregateDispatch:
        return fx.order_aggregate(self.behaviour, self.seen)

    def dispatch(self, request) -> None:
        if self.recorded_at is not None:
            request.recorded_at.CopyFrom(self.recorded_at)
        order = self.order()
        is_command = isinstance(request, handler_pb2.HandleRequest)
        call = order.handle if is_command else order.record
        self.handled = True
        try:
            self.answer, self.err = call(request), None
        except CodedError as exc:
            self.answer, self.err = None, exc

    def the_error(self) -> CodedError:
        """The error the scenario's call failed with: one of C-0670's
        conditions, a ReactToRefusal's, or the handled input's."""
        if self.outcome_ran:
            assert self.outcome is not None, "expected the condition refused"
            return self.outcome
        if self.translated_called:
            assert self.translate_err is not None, "expected ReactToRefusal to fail"
            return self.translate_err
        assert self.err is not None, f"answered, not refused: {self.answer}"
        return self.err

    def accepted(self):
        assert self.err is None, f"refused: {self.err}"
        accepted = fx.accepted_of(self.answer)
        assert accepted is not None, f"not accepted: {self.answer}"
        return accepted

    def observed(self) -> fx.OrderObserved:
        assert self.seen, "business code ran"
        return self.seen[-1]

    def condition(self, run) -> None:
        self.outcome_ran = True
        try:
            run()
            self.outcome = None
        except CodedError as exc:
            self.outcome = exc


@pytest.fixture
def world() -> World:
    return World()


def _payload(event) -> tuple[str, str]:
    """An orders.v1 payload's type name and its field-1 text."""
    try:
        text = order_pb2.ItemAdded.FromString(event.value).item
    except Exception:  # noqa: BLE001 - a payload whose field 1 is no text
        text = ""
    return (fx.type_name(event), text)


def _answered(world) -> list[tuple[str, str]]:
    return [_payload(e) for e in world.accepted().events]


def _status_name(code: int) -> str:
    return GrpcCode(code).name


def _failure(text: str) -> fx.Fails:
    """A failure as a scenario names it, after "business code for X "."""
    quoted = _quoted(text)
    code_match = re.search(r"code (\w+)", text)
    arg_match = re.search(r'and arg (\w+) "([^"]*)"', text)
    args = ((arg_match.group(1), arg_match.group(2)),) if arg_match else ()
    if text.startswith("refuses with the refusal object ItemOutOfStock"):
        return fx.Fails("refuses", item=quoted[0], on_hand=int(text.rsplit(" ", 1)[-1]))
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
    if text.startswith("fails with an unclassified error"):
        return fx.Fails("errs", text=quoted[0] if quoted else "")
    if text.startswith("panics with "):
        return fx.Fails("panics", text=quoted[0])
    raise AssertionError(f"no failure {text}")


# --- the version ---------------------------------------------------------------


@given(parsers.re(r'an "order" business binary built as version "(?P<version>[^"]*)"'))
def _order_binary(world, version):
    world.behaviour.program_version = version


@given(
    parsers.re(r'a "fulfillment" process manager built as version "(?P<version>[^"]*)"')
)
def _fulfillment(world, version):
    world.pm_version = version


def _pm_react(world, sequences) -> None:
    pm = fx.fulfillment_pm(world.pm_version, world.pm_sends)
    world.pm_answer = pm.react(fx.order_placed_delivery(sequences))


@when("the process manager handles an OrderPlaced event")
def _pm_handles(world):
    _pm_react(world, [0])


@given(
    'a "fulfillment" process manager whose business code answers an OrderPlaced event with a FulfillmentStarted event and a ReserveStock command'
)
def _pm_sending(world):
    world.pm_sends = True


@when(
    parsers.re(
        r'the process manager is handed a book of order "order-1" holding OrderPlaced at sequence (?P<at>\d+), over its state with no prior events'
    )
)
def _pm_handed(world, at):
    _pm_react(world, [int(at)])


@then(parsers.re(r'the answer reports rules version "(?P<version>[^"]*)"'))
def _reports(world, version):
    if world.pm_answer is not None:
        reported = world.pm_answer.rules_version
    else:
        assert world.err is None, f"refused: {world.err}"
        reported = world.answer.rules_version
    assert reported == version


@then("the answer's state has FulfillmentStarted folded in")
def _pm_state(world):
    assert world.pm_answer.state == pack(order_pb2.FulfillmentState(placed=1))


@then(
    parsers.re(
        r"the answer's events are one FulfillmentStarted payload, paired with sequence (?P<cause>\d+) as its cause"
    )
)
def _pm_events(world, cause):
    answered = [(fx.type_name(e.event), e.cause) for e in world.pm_answer.events]
    assert answered == [("orders.v1.FulfillmentStarted", fx.seq(int(cause)))]


@then(
    parsers.re(
        r"the answer's one output is a ReserveStock in the command arm naming sequence (?P<cause>\d+) as its cause"
    )
)
def _pm_output(world, cause):
    outputs = list(world.pm_answer.outputs)
    assert len(outputs) == 1, "one output"
    assert outputs[0].WhichOneof("body") == "command"
    assert outputs[0].command.type_url == "/orders.v1.ReserveStock"
    assert outputs[0].cause == fx.seq(int(cause))


@given(
    parsers.re(
        r'a delivered snapshot of the order state recorded under rules version "(?P<version>[^"]*)"'
    )
)
def _delivered_snapshot(world, version):
    world.snapshot = fx.order_snapshot(["fig"], version)


@when(parsers.re(r'AddItem "(?P<item>[^"]*)" is handled over that snapshot'))
def _over_snapshot(world, item):
    world.dispatch(fx.order_command("AddItem", item, (), world.snapshot))


@then("business code decides on the snapshot's state")
def _decided_on_snapshot(world):
    assert world.observed().items == ("fig",)


@then("the command is accepted")
def _command_accepted(world):
    world.accepted()


# --- registration (C-0580) -----------------------------------------------------


@given('the "order" business binary has its "order" aggregate registered')
def _order_registered(world):
    world.router = Router()
    world.router.register_aggregate(world.order())


def _second(kind: str, name: str):
    if kind == "aggregate":
        return AggregateDispatch(name, name, Rebuilder(order_pb2.OrderState))
    if kind == "policy":
        return PolicyDispatch(name, "inventory")
    if kind == "process manager":
        return ProcessManagerDispatch(name, name, Rebuilder(order_pb2.FulfillmentState))
    return ProjectorDispatch(name, lambda: None)


@when(
    parsers.re(
        r'an? (?P<kind>aggregate|policy|process manager|projector) component "(?P<name>[^"]*)" is registered in the same business process'
    )
)
def _second_registered(world, kind, name):
    register = {
        "aggregate": world.router.register_aggregate,
        "policy": world.router.register_policy,
        "process manager": world.router.register_process_manager,
        "projector": world.router.register_projector,
    }[kind]
    try:
        register(_second(kind, name))
    except CodedError as exc:
        world.second_err = exc


@then(parsers.re(r"the registration is refused INTERNAL with reason (?P<reason>\w+)"))
def _registration_refused(world, reason):
    err = world.second_err
    assert err is not None, "refused"
    assert err.code == reason
    assert err.grpc == GrpcCode.INTERNAL


@then('the business process describes only the "order" aggregate')
def _describes_only_order(world):
    described = describe(world.router.component)
    assert described.name == "order"
    assert described.WhichOneof("kind") == "aggregate"


# --- the state on every answer (C-0570) ------------------------------------------


@given("business code that never mentions snapshots")
def _never_mentions_snapshots(world):
    pass


@when(
    parsers.re(
        r'(?P<delivery>.+) is (?:handled|recorded) over ItemAdded "(?P<prior>[^"]*)"'
    )
)
def _delivery_over(world, delivery, prior):
    history = [("ItemAdded", prior)]
    if delivery == "a command that business code answers with no events":
        world.dispatch(fx.order_command("Acknowledge", "", history))
    elif delivery.startswith("a fact "):
        name = delivery.removeprefix("a fact ").split(" ")[0]
        world.dispatch(fx.order_fact(name, _quoted(delivery)[0], history))
    else:
        name = delivery.split(" ")[0]
        world.dispatch(fx.order_command(name, _quoted(delivery)[0], history))


def _answered_state(world):
    state = world.accepted().state
    assert state.type_url, "the answer's state"
    return fx.read_order_state(state)


@then(
    parsers.re(
        r"the answer carries the order state with (?P<described>.+) as its state"
    )
)
def _answer_state(world, described):
    if described == "both folded in":
        # C-0848: ItemAdded "apple" and OrderNoteAdded "restock apple".
        _, items, _, notes = _answered_state(world)
        assert items == [("apple", 1)]
        assert notes == "restock apple"
        return
    quoted = _quoted(described)
    if described.endswith("delivered"):
        items, delivered = quoted[:-1], quoted[-1:]
    else:
        items, delivered = quoted, []
    type_url, answered_items, answered_delivered, _ = _answered_state(world)
    assert (type_url, answered_items, answered_delivered) == (
        "/orders.v1.OrderState",
        sorted((item, 1) for item in items),
        delivered,
    )


# --- inputs ----------------------------------------------------------------------


@when(parsers.re(r'(?P<name>\w+) "(?P<item>[^"]*)" is handled over no prior events'))
def _handled(world, name, item):
    world.dispatch(fx.order_command(name, item))


@when(
    parsers.re(
        r'a fact (?P<name>\w+) "(?P<item>[^"]*)" is recorded over no prior events'
    )
)
def _fact_recorded(world, name, item):
    world.dispatch(fx.order_fact(name, item))


@then("business code is not invoked")
def _not_invoked(world):
    assert world.seen == []


# --- answers: a business answer is OK, a status no business answer (14.124) ------


@given(
    parsers.re(
        r"business code for AddItem (?P<fails>refuses with .*|fails with .*|panics with .*)"
    )
)
def _add_item_fails(world, fails):
    world.behaviour.fails = _failure(fails)


@given(parsers.re(r"business code for the fact ItemDelivered (?P<fails>fails with .*)"))
def _fact_fails(world, fails):
    world.behaviour.fact = "fails"
    world.behaviour.fact_fails = _failure(fails)


@given(
    parsers.re(
        r'business code for the fact ItemDelivered fails by passing the refusal object ItemOutOfStock with item "(?P<item>[^"]*)" and on_hand (?P<on_hand>\d+) through Bug::from_error'
    )
)
def _fact_fails_from_error(world, item, on_hand):
    # A fact's handler fails only with a bug: the refusal reaches the answer
    # only through its explicit conversion, Refused.as_bug (Rust's
    # Bug::from_error), which fail_as_bug applies.
    world.behaviour.fact = "fails"
    world.behaviour.fact_fails = fx.Fails("refuses", item=item, on_hand=int(on_hand))


@then(
    parsers.re(r"the call fails with status (?P<status>\w+) and reason (?P<reason>\w+)")
)
def _call_fails(world, status, reason):
    err = world.the_error()
    assert err.code == reason, f"the reason key ({err})"
    assert _status_name(err.grpc) == status, "the gRPC status"


@then("neither an accepted nor a refused answer is given")
def _no_answer(world):
    assert world.handled and world.err is not None and world.answer is None


@then("the answer is accepted")
def _answer_accepted(world):
    world.accepted()


@then("the call does not fail")
def _does_not_fail(world):
    if world.react_answer is not None or world.react_err is not None:
        assert world.react_err is None, world.react_err
        return
    assert world.err is None, f"failed: {world.err}"
    assert world.answer is not None


def _refused(world):
    assert world.err is None, f"failed, not refused: {world.err}"
    typed = fx.refused_of(world.answer)
    assert typed is not None, f"not refused: {world.answer}"
    return typed


@then(
    parsers.re(
        r'the answer is refused, carrying (?:the|that) ItemOutOfStock(?: with item "(?P<item>[^"]*)" and on_hand (?P<on_hand>\d+))?'
    )
)
def _refused_out_of_stock(world, item, on_hand):
    # "that ItemOutOfStock" is the one the step refused with: "apple", 0.
    expected = order_pb2.ItemOutOfStock(
        item="apple" if item is None else item,
        on_hand=0 if on_hand is None else int(on_hand),
    )
    typed = _refused(world)
    assert typed.type_url == "/orders.v1.ItemOutOfStock"
    assert order_pb2.ItemOutOfStock.FromString(typed.value) == expected


@then(
    parsers.re(
        r'the answer is refused, carrying the PriceMoved with item "(?P<item>[^"]*)"'
    )
)
def _refused_price_moved(world, item):
    typed = _refused(world)
    assert typed.type_url == "/orders.v1.PriceMoved"
    assert order_pb2.PriceMoved.FromString(typed.value) == order_pb2.PriceMoved(
        item=item
    )


@then(parsers.re(r'the answer\'s events are one ItemAdded "(?P<item>[^"]*)" payload'))
def _one_item_added(world, item):
    assert _answered(world) == [("orders.v1.ItemAdded", item)]


@then("the answer carries no cover, no sequence, no command id and no event metadata")
def _no_coordinator_fields(world):
    # An accepted answer is the events as payloads and the state, beside the
    # program version: it has no field for anything the coordinator stamps.
    accepted = world.accepted()
    assert {f.name for f in accepted.DESCRIPTOR.fields} == {"events", "state"}
    for event in accepted.events:
        assert event.DESCRIPTOR.full_name == "google.protobuf.Any"


@then("the answer carries no refusal_type and no status details")
def _no_refusal_parts(world):
    # A status carries its key and args only: no refusal object rides it.
    err = world.the_error()
    assert "refusal_type" not in err.extras, err.extras


# --- typed refusals (decisions 14.82, 14.124) ---------------------------------------


@given(
    parsers.re(
        r'business code refuses AddItem with the refusal object ItemOutOfStock with item "(?P<item>[^"]*)" and on_hand (?P<on_hand>\d+)'
    )
)
def _refuses_out_of_stock(world, item, on_hand):
    world.behaviour.fails = fx.Fails("refuses", item=item, on_hand=int(on_hand))


@given("AddItem declares no refuses types")
def _no_refuses(world):
    pass


@given(
    parsers.re(
        r'business code rejects AddItem with code (?P<code>\w+) and arg (?P<name>\w+) "(?P<value>[^"]*)", and logs "(?P<logs>[^"]*)" for itself'
    )
)
def _rejects_untyped(world, code, name, value, logs):
    # A command whose refuses names nothing cannot refuse: there is no
    # untyped rejection, so business code's own key is a bug's cause.
    world.behaviour.fails = fx.Fails("bug", code=code, args=((name, value),), logs=logs)


@given("AddItem declares the refusal PriceMoved")
def _declares_price_moved(world):
    pass


@given(
    parsers.re(
        r'business code refuses AddItem with the refusal object PriceMoved with item "(?P<item>[^"]*)", and logs "(?P<logs>[^"]*)" for itself'
    )
)
def _refuses_price_moved(world, item, logs):
    world.behaviour.fails = fx.Fails("price_moved", item=item, logs=logs)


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
        err = world.second_err or world.the_error()
        assert err.extras.get("registered") == registered
        assert err.extras.get("refused") == refused
        return
    err = world.the_error()
    # A trailing gloss (", the refusal's key") is the spec's prose.
    metadata = metadata.split(", the ", 1)[0]
    extras = err.extras
    if metadata == "no other metadata":
        assert extras == {}, extras
    elif metadata == "no cause":
        assert not any(k == "cause" or k.startswith("cause.") for k in extras), extras
    elif metadata.startswith("no "):
        assert metadata.removeprefix("no ") not in extras, extras
    else:
        for name, value in _expected_metadata(metadata):
            if value is None:
                assert extras.get(name), f"error info carries {name} ({extras})"
            else:
                assert extras.get(name) == value, f"error info {name} ({extras})"


@then(parsers.re(r'no part of the answer carries the text "(?P<text>[^"]*)"'))
def _no_text(world, text):
    if world.err is None and world.answer is not None and not world.outcome_ran:
        shown = [str(world.answer), world.answer.SerializeToString().decode("latin-1")]
    else:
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
    world.condition(
        lambda: world.order().handle(fx.order_command("AddItem", "apple", history))
    )


@when(
    parsers.re(
        r"the state fold fails on an event the command emitted at sequence (?P<at>\d+)"
    )
)
def _fold_emitted(world, at):
    request = fx.order_command("AddItem", fx.ROTTEN, _items(int(at)))
    world.condition(lambda: world.order().handle(request))


@when(parsers.re(r'a command of type "(?P<url>[^"]*)" arrives'))
def _command_of_type(world, url):
    request = fx.order_command("AddItem", "x")
    request.command.page.payload.type_url = url
    world.condition(lambda: world.order().handle(request))


@when(parsers.re(r'a fact of type "(?P<url>[^"]*)" arrives'))
def _fact_of_type(world, url):
    request = fx.order_fact("ItemDelivered", "x")
    request.fact.page.payload.type_url = url
    world.condition(lambda: world.order().record(request))


@when("a fact ItemDelivered arrives whose payload does not decode")
def _undecodable_fact(world):
    request = fx.order_fact("ItemDelivered", "x")
    request.fact.page.payload.value = b"\xff\xff\xff"
    world.condition(lambda: world.order().record(request))


def _sent_reserve_stock() -> types_pb2.CommandBook:
    """The ReserveStock the order-fulfillment policy sent: to "inventory"
    "inv-7", produced by the OrderPlaced of "order" "order-1" at sequence 3,
    as the coordinator stamped it."""
    page = types_pb2.CommandPage(
        payload=pack(order_pb2.ReserveStock(item="apple")),
        command_id=fx.uuid_of("reserve-1"),
        correlation_id=fx.uuid_of("order-1"),
    )
    page.produced.causation.stream.CopyFrom(fx.cover_of("order", "order-1"))
    page.produced.causation.sequence.CopyFrom(fx.seq(3))
    page.produced.component = "order-fulfillment"
    page.produced.depth = 1
    return types_pb2.CommandBook(cover=fx.cover_of("inventory", "inv-7"), page=page)


def _refused_command(refusal) -> types_pb2.RefusedCommand:
    return types_pb2.RefusedCommand(
        trigger=fx.order_placed_book([3]),
        command=_sent_reserve_stock(),
        refusal=refusal,
    )


def _stock_short(item: str, on_hand: int):
    return pack(order_pb2.StockShort(item=item, on_hand=on_hand))


@when(
    "a policy written by hand with no refusal callback is given a refusal of a ReserveStock it sent"
)
def _no_refusal_callback(world):
    router = Router()
    router.register_policy(PolicyDispatch("order-fulfillment", "inventory"))
    refused = _refused_command(_stock_short("apple", 0))
    world.condition(lambda: router.dispatch_react_to_refusal(refused))


@when('a policy is dispatched to the business process hosting the "order" aggregate')
def _policy_to_aggregate(world):
    router = Router()
    router.register_aggregate(world.order())
    request = policy_pb2.ReactRequest(events=fx.order_placed_book([0]))
    world.condition(lambda: router.dispatch_react(request))


@when('the router is built with the "order" aggregate and then a "payment" aggregate')
def _two_components(world):
    def build():
        router = Router()
        router.register_aggregate(world.order())
        router.register_aggregate(
            AggregateDispatch("payment", "payment", Rebuilder(order_pb2.OrderState))
        )

    world.condition(build)


# --- Emit (decision 14.104) --------------------------------------------------------


@given(
    parsers.re(
        r'business code for AddItem returns Emit of ItemAdded "(?P<item>[^"]*)", then a step that records OrderNoteAdded "(?P<note>[^"]*)" when an item\'s quantity reaches 1 and continues nowhere'
    )
)
def _emit_restock(world, item, note):
    world.behaviour.returns = "restock"


@given(
    parsers.re(
        r'business code for AddItem returns Emit of ItemAdded "(?P<item>[^"]*)", then a step'
    )
)
def _emit_observing(world, item):
    world.behaviour.returns = "observe"


@given(
    parsers.re(
        r'business code for AddItem returns Emit of ItemAdded "(?P<item>[^"]*)", then a step that (?P<fails>refuses with .*|fails with .*)'
    )
)
def _emit_failing(world, item, fails):
    world.behaviour.returns = "fails"
    world.behaviour.step_fails = _failure(fails)


@given(
    parsers.re(
        r'business code for AddItem returns Emit of ItemAdded "(?P<item>[^"]*)", then (?P<n>\d+) steps, each recording one OrderNoteAdded and continuing to the next'
    )
)
def _emit_chain(world, item, n):
    world.behaviour.returns = "chain"
    world.behaviour.chain = int(n)


@given(
    parsers.re(
        r'business code for the fact ItemDelivered returns FactEmit of the fact\'s own event, then a step that records OrderNoteAdded "(?P<note>[^"]*)"'
    )
)
def _fact_emit(world, note):
    # A fact's handler answers the same Emit a command's does: Python has
    # one type where Rust has Emit and FactEmit.
    world.behaviour.fact = "delivered_note"


@then(
    parsers.re(
        r'the answer\'s events are ItemAdded "(?P<item>[^"]*)" and OrderNoteAdded "(?P<note>[^"]*)", in that order'
    )
)
def _item_then_note(world, item, note):
    assert _answered(world) == [
        ("orders.v1.ItemAdded", item),
        ("orders.v1.OrderNoteAdded", note),
    ]


@then(parsers.re(r"the step saw items (?P<listed>.+) in its state"))
def _step_saw(world, listed):
    assert world.behaviour.step_seen, "the step ran"
    assert world.behaviour.step_seen[-1].items == tuple(sorted(_quoted(listed)))


@then("no events are answered")
def _no_events_answered(world):
    # A refused answer has no accepted arm, and a failed call no answer.
    assert fx.accepted_of(world.answer) is None


@then(
    parsers.re(
        r'the answer\'s events are the fact\'s own event and OrderNoteAdded "(?P<note>[^"]*)", in that order'
    )
)
def _fact_then_note(world, note):
    assert _answered(world) == [
        ("orders.v1.ItemDelivered", "apple"),
        ("orders.v1.OrderNoteAdded", note),
    ]


@then(
    parsers.re(
        r'the answer\'s events are ItemAdded "(?P<item>[^"]*)" and (?P<n>\d+) OrderNoteAdded events, in order'
    )
)
def _item_then_notes(world, item, n):
    expected = [("orders.v1.ItemAdded", item)]
    expected += [
        ("orders.v1.OrderNoteAdded", f"note {k}") for k in range(1, int(n) + 1)
    ]
    assert _answered(world) == expected


@then("the call is not refused")
def _not_refused(world):
    world.accepted()


@given(
    parsers.re(
        r'a step that records OrderNoteAdded "(?P<note>[^"]*)" (?P<when>only while no such note is in the state|whenever it runs)'
    )
)
def _step_under_check(world, note, when):
    world.step_kind = when


@given(
    parsers.re(
        r'a fact step that records OrderNoteAdded "(?P<note>[^"]*)" (?P<when>only while no such note is in the state|whenever it runs)'
    )
)
def _fact_step_under_check(world, note, when):
    world.step_kind = when


def _check(world, step) -> None:
    state = order_pb2.OrderState()
    state.items["apple"] = 1
    world.step_checked = True
    try:
        world.order().check_step_idempotent(state, CommandContext(), step)
        world.step_check = None
    except NotIdempotent as verdict:
        world.step_check = verdict


@when("the client library's step-idempotence test helper runs it")
def _helper_runs(world):
    if world.step_kind == "whenever it runs":
        _check(world, lambda _state, _ctx: Emit.of(fx.note("restock apple")))
    else:
        _check(world, fx.restock_step("apple"))


@when("the client library's fact step-idempotence test helper runs it")
def _fact_helper_runs(world):
    # A fact's step answers the same Emit: the one helper checks both.
    def only_while_absent(state, _ctx):
        if state.notes == "delivered apple":
            return Emit()
        return Emit.of(fx.note("delivered apple"))

    if world.step_kind == "whenever it runs":
        _check(world, lambda _state, _ctx: Emit.of(fx.note("delivered apple")))
    else:
        _check(world, only_while_absent)


@then(
    parsers.re(
        r"the helper (?P<verdict>passes|fails, naming the events the second run emitted)"
    )
)
def _helper_verdict(world, verdict):
    assert world.step_checked, "the helper ran"
    if verdict == "passes":
        assert world.step_check is None, world.step_check
        return
    assert world.step_check is not None, "the helper passed"
    note = world.step_check.emitted
    assert world.step_check.failed is None and not world.step_check.continued
    assert len(note) == 1 and fx.type_name(note[0]) == "orders.v1.OrderNoteAdded"
    assert order_pb2.OrderNoteAdded.FromString(note[0].value).note in (
        "restock apple",
        "delivered apple",
    )


# --- folding what it is given (C-0688; decision 14.40) -------------------------------


@given(
    parsers.re(
        r'a delivered snapshot at sequence (?P<at>\d+) of the order state with item "(?P<item>[^"]*)"'
    )
)
def _snapshot_at(world, at, item):
    snapshot = fx.order_snapshot([item], "1.0.0")
    snapshot.sequence.CopyFrom(fx.seq(int(at)))
    world.snapshot = snapshot


@given(parsers.re(r"the delivery's pages are (?P<listed>.+)"))
def _delivery_pages(world, listed):
    # `ItemAdded "plum" at sequence 5 and ItemAdded "fig" at sequence 6`.
    world.delivery_pages = [
        fx.event_page(
            int(part.rsplit(" ", 1)[-1]),
            pack(order_pb2.ItemAdded(item=_quoted(part)[0])),
        )
        for part in listed.split(" and ")
    ]


@when(parsers.re(r'AddItem "(?P<item>[^"]*)" is handled over that delivery'))
def _over_delivery(world, item):
    request = fx.order_command("AddItem", item, (), world.snapshot)
    del request.history.pages[:]
    request.history.pages.extend(world.delivery_pages)
    last = world.delivery_pages[-1].sequence.sequence if world.delivery_pages else -1
    request.history.next_sequence.CopyFrom(fx.seq(last + 1))
    world.dispatch(request)


@then(parsers.re(r"business code saw items (?P<listed>.+) in its state"))
def _saw_items(world, listed):
    assert world.observed().items == tuple(sorted(_quoted(listed)))


# --- policies: React and ReactToRefusal ------------------------------------------------


@given(
    parsers.re(
        r'an? "(?P<name>[^"]*)" policy translating "(?P<source>[^"]*)" events into "(?P<target>[^"]*)" inputs'
    )
)
def _policy_translating(world, name, source, target):
    world.policy = (name, source, target)


def _reserve_stock(root):
    return command(root, order_pb2.ReserveStock(item="apple"))


def _stock_hold_requested():
    return fact(fx.uuid_of("inv-7"), order_pb2.StockHoldRequested(item="apple"))


@given("its business code answers each OrderPlaced event with one ReserveStock command")
def _answers_reserve_stock(world):
    world.policy_outputs = [_reserve_stock(fx.uuid_of("inv-7"))]


@given(
    "its business code answers an OrderPlaced event with a ReserveStock command that names no root"
)
def _answers_rootless(world):
    world.policy_outputs = [_reserve_stock(None)]


@given(
    "its business code answers an OrderPlaced event with a ReserveStock command and then a StockHoldRequested fact"
)
def _answers_command_then_fact(world):
    world.policy_outputs = [
        _reserve_stock(fx.uuid_of("inv-7")),
        _stock_hold_requested(),
    ]


def _react(world, trigger) -> None:
    name, source, target = world.policy
    outputs = world.policy_outputs
    policy = PolicyDispatch(name, target).on_event(
        source, "orders.v1.OrderPlaced", lambda _e, _c: list(outputs)
    )
    router = Router()
    router.register_policy(policy)
    try:
        world.react_answer = router.dispatch_react(
            policy_pb2.ReactRequest(events=trigger)
        )
    except CodedError as exc:
        world.react_err = exc


@when(
    parsers.re(
        r'React is handed a book of order "order-1" holding OrderPlaced at sequences (?P<a>\d+) and (?P<b>\d+)'
    )
)
def _react_at(world, a, b):
    _react(world, fx.order_placed_book([int(a), int(b)]))


@when("React is handed a book holding only that OrderPlaced event")
def _react_that(world):
    _react(world, fx.order_placed_book([THAT_EVENT]))


def _reacted(world) -> list:
    assert world.react_err is None, world.react_err
    assert world.react_answer is not None, "the policy reacted"
    return list(world.react_answer.outputs)


def _caused(outputs, cause: int) -> list:
    """``outputs`` as the router answers them for the event at ``cause``."""
    named = []
    for output in outputs:
        copy = type(output)()
        copy.CopyFrom(output)
        copy.cause.CopyFrom(fx.seq(cause))
        named.append(copy)
    return named


@then("the answer holds two ReserveStock outputs in the command arm")
def _two_reserve_outputs(world):
    outputs = _reacted(world)
    assert len(outputs) == 2
    for output in outputs:
        assert output.WhichOneof("body") == "command"
        assert output.command.type_url == "/orders.v1.ReserveStock"


@then(
    parsers.re(
        r"the first names sequence (?P<a>\d+) as its cause and the second sequence (?P<b>\d+)"
    )
)
def _causes_in_order(world, a, b):
    assert [o.cause for o in _reacted(world)] == [fx.seq(int(a)), fx.seq(int(b))]


@then(
    "the answer's one output carries that ReserveStock in the command arm, with no root, naming that event as its cause"
)
def _rootless_output(world):
    assert _reacted(world) == _caused([_reserve_stock(None)], THAT_EVENT)
    assert not _reacted(world)[0].HasField("root")


@then("the output carries no aggregate, no edition, no command id and no correlation")
def _output_carries_nothing_else(world):
    # An Output is a root, a payload in its arm and its cause (decision
    # 14.78): it has no field to carry anything else in.
    fields = {f.name for f in _reacted(world)[0].DESCRIPTOR.fields}
    assert fields == {"root", "command", "fact", "cause"}


@then(
    "the answer's outputs are the ReserveStock in the command arm and then the StockHoldRequested in the fact arm, unchanged"
)
def _command_then_fact(world):
    expected = [_reserve_stock(fx.uuid_of("inv-7")), _stock_hold_requested()]
    assert _reacted(world) == _caused(expected, THAT_EVENT)


@given(
    parsers.re(
        r'an "(?P<name>[^"]*)" policy whose sends lists the "order" fact StockUnavailable, and whose refusal callback answers a ReserveStock refused StockShort with that fact for the trigger\'s root'
    )
)
def _callback_translates(world, name):
    world.policy = (name, "order", "inventory")
    world.callback = True


@given(
    parsers.re(
        r'an "(?P<name>[^"]*)" policy whose refusal callback answers a Bug for every refusal but StockShort'
    )
)
def _callback_bugs(world, name):
    world.policy = (name, "order", "inventory")
    world.callback = True


def _react_to_refusal(world, typed) -> None:
    name, _source, target = world.policy
    policy = PolicyDispatch(name, target).sending("orders.v1.StockUnavailable")
    translated = world.translated

    def refused(command_payload, refusal, ctx):
        translated.append((command_payload, refusal))
        if fx.type_name(refusal) != "orders.v1.StockShort":
            # Every other refusal answers a Bug (decision 14.89).
            raise Bug("UNHANDLED_REFUSAL")
        short = order_pb2.StockShort.FromString(refusal.value)
        root = ctx.trigger.cover.root if ctx.trigger.cover is not None else None
        return [fact(root, order_pb2.StockUnavailable(item=short.item))]

    if world.callback:
        policy.on_refused(refused)
    router = Router()
    router.register_policy(policy)
    world.translated_called = True
    try:
        world.translate_answer = router.dispatch_react_to_refusal(
            _refused_command(typed)
        )
    except CodedError as exc:
        world.translate_err = exc


@when(
    parsers.re(
        r'ReactToRefusal is handed the refusal StockShort with item "(?P<item>[^"]*)" and on_hand (?P<on_hand>\d+) of a ReserveStock it sent'
    )
)
def _translate_stock_short(world, item, on_hand):
    _react_to_refusal(world, _stock_short(item, int(on_hand)))


@when("ReactToRefusal is handed a refusal of another type of a ReserveStock it sent")
def _translate_other(world):
    _react_to_refusal(world, pack(order_pb2.ItemOutOfStock(item="apple", on_hand=0)))


@then("the callback is called with that ReserveStock and that StockShort")
def _callback_called(world):
    assert len(world.translated) == 1, "called once"
    command_payload, refusal = world.translated[0]
    assert command_payload == _sent_reserve_stock().page.payload
    assert refusal == _stock_short("apple", 0)


@then(
    "the answer's outputs are the StockUnavailable in the fact arm, with the trigger's root and the trigger as its cause"
)
def _answer_is_stock_unavailable(world):
    assert world.translate_err is None, world.translate_err
    root = fx.order_placed_book([3]).cover.root
    expected = fact(root, order_pb2.StockUnavailable(item="apple"))
    assert list(world.translate_answer.outputs) == _caused([expected], 3)


@then("the answer sets no cover, no provenance and no identity")
def _answer_sets_nothing_else(world):
    # ReactResponse is outputs alone (decision 14.140).
    assert world.translate_err is None, world.translate_err
    fields = {f.name for f in world.translate_answer.DESCRIPTOR.fields}
    assert fields == {"outputs"}


@then("no output is answered")
def _no_output(world):
    assert world.translate_err is not None and world.translate_answer is None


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
    assert world.observed().recorded_at == _timestamp(at)


@then("business code read no clock of its own for it")
def _read_no_clock(world):
    # The order fixtures read no clock: what business code read is the
    # delivery's acceptance time, exactly.
    assert world.observed().recorded_at == world.recorded_at
