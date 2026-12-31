"""Step defs for parity/client/command_builder.feature.

Every scenario drives the real :class:`angzarr_client.builder.CommandBuilder`
obtained from a real :class:`CommandHandlerClient` (``command`` /
``command_new``) whose gRPC stub is a :class:`RecordingStub`. Steps record
only what the scenario sets into a recipe; the builder is then run with
exactly those calls, so its own defaults and validation decide the outcome.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace

import pytest
from google.protobuf.message import Message
from google.protobuf.wrappers_pb2 import StringValue
from pytest_bdd import given, parsers, scenarios, then, when

from angzarr_client._pb import (
    CommandBook,
    CommandResult,
    Cover,
    EventBook,
    ReferenceBook,
)
from angzarr_client.builder import CommandBuilder
from angzarr_client.client import CommandHandlerClient
from angzarr_client.error_codes import codes
from angzarr_client.errors import ClientError
from angzarr_client.helpers import full_type_url, uuid_to_proto
from angzarr_client.proto.io.angzarr.transport.distributed.v1 import (
    command_handler_pb2 as coordinator_pb2,
)
from tests.fixtures import CreateOrder
from tests.marked import AddItem, RecordPriceSeen, RecordShipmentDispatch

from ._fakes import RecordingStub

scenarios("parity/client/command_builder.feature")


TEST_COMMAND_URL = "/test.TestCommand"


def _root_for(label: str) -> uuid.UUID:
    """Deterministic root for a scenario label (cross-language byte parity)."""
    return uuid.uuid5(uuid.NAMESPACE_OID, label)


def _create_order() -> CreateOrder:
    return CreateOrder(order_id="o-1", customer_id="c-1")


def _test_command() -> StringValue:
    return StringValue(value="test")


@dataclass
class _Recipe:
    """What a scenario asked the builder to do."""

    domain: str = ""
    # None -> client.command_new (auto-generated root).
    root: uuid.UUID | None = None
    # The command's id, the caller's; None names none.
    id: str | None = "0192f3a4-5b6c-7d8e-9f01-23456789ab00"
    # A UUID's text form.
    correlation_id: str | None = None
    # (type_url, message) passed to with_command.
    command: tuple[str, Message] | None = None
    # Type URL set on its own via with_type_url.
    type_url: str | None = None
    # Encoded payload set on its own via with_payload.
    payload: bytes | None = None
    # Handling.expected_sequence via with_expected_sequence; None sends none.
    expected_sequence: int | None = None


def _apply(client: CommandHandlerClient, r: _Recipe) -> CommandBuilder:
    b = (
        client.command(r.domain, r.root)
        if r.root is not None
        else client.command_new(r.domain)
    )
    if r.id is not None:
        b = b.with_id(r.id)
    if r.correlation_id is not None:
        b = b.with_correlation_id(r.correlation_id)
    if r.command is not None:
        b = b.with_command(*r.command)
    if r.type_url is not None:
        b = b.with_type_url(r.type_url)
    if r.payload is not None:
        b = b.with_payload(r.payload)
    if r.expected_sequence is not None:
        b = b.with_expected_sequence(r.expected_sequence)
    return b


def _canned_response() -> CommandResult:
    return CommandResult(
        accepted=coordinator_pb2.Accepted(
            events=EventBook(cover=Cover(aggregate="orders"))
        )
    )


@dataclass
class _World:
    stub: RecordingStub = field(default_factory=RecordingStub)
    client: CommandHandlerClient | None = None
    recipe: _Recipe = field(default_factory=_Recipe)
    built: CommandBook | None = None
    build_error: Exception | None = None
    built_pair: list[CommandBook] = field(default_factory=list)
    pair_roots: list[uuid.UUID] = field(default_factory=list)
    executed: CommandResult | None = None
    shortcut_root: uuid.UUID | None = None

    def build(self) -> None:
        assert self.client is not None, "a CommandHandlerClient was arranged"
        try:
            self.built = _apply(self.client, self.recipe).build()
            self.build_error = None
        except ClientError as e:
            self.built = None
            self.build_error = e

    def book(self) -> CommandBook:
        assert self.build_error is None, f"build failed: {self.build_error!r}"
        assert self.built is not None, "a command was built"
        return self.built


@pytest.fixture
def state() -> _World:
    return _World()


def _root_bytes(book: CommandBook) -> bytes:
    assert book.cover.HasField("root"), "root present"
    raw = bytes(book.cover.root.value)
    assert len(raw) == 16, "16-byte UUID root"
    return raw


# ---------------------------------------------------------------------------
# Arrangement
# ---------------------------------------------------------------------------


@given("a mock CommandHandlerClient for testing")
def _given_mock_client(state: _World) -> None:
    state.stub = RecordingStub()
    state.stub.responses["Handle"] = _canned_response()
    state.client = CommandHandlerClient.from_stub(state.stub)


@given(
    "each command is built with an id of the caller's, "
    "where a scenario says nothing else"
)
def _given_ids(state: _World) -> None:
    assert state.recipe.id is not None


@given("a CommandHandlerClient implementation")
def _given_client_impl(state: _World) -> None:
    state.client = CommandHandlerClient.from_stub(RecordingStub())


@given(parsers.parse('a builder configured for aggregate "{domain}"'))
def _given_builder_configured(state: _World, domain: str) -> None:
    state.recipe.domain = domain


# ---------------------------------------------------------------------------
# Recipe steps
# ---------------------------------------------------------------------------


@when(parsers.parse('I build a command for aggregate "{domain}" root "{root}"'))
def _when_build_domain_root(state: _World, domain: str, root: str) -> None:
    state.recipe.domain = domain
    state.recipe.root = _root_for(root)


@when(parsers.parse('I build a command for aggregate "{domain}"'))
def _when_build_domain(state: _World, domain: str) -> None:
    state.recipe.domain = domain
    state.recipe.root = uuid.uuid4()


@when(parsers.parse('I build a command for a new root in aggregate "{domain}"'))
def _when_build_new_aggregate(state: _World, domain: str) -> None:
    state.recipe.domain = domain
    state.recipe.root = None


@when(parsers.parse('I set the command type to "{type_name}"'))
def _when_set_type(state: _World, type_name: str) -> None:
    assert type_name == "CreateOrder", "fixtures provide CreateOrder"
    state.recipe.type_url = full_type_url(CreateOrder)


@when("I set the command payload")
def _when_set_payload(state: _World) -> None:
    state.recipe.payload = _create_order().SerializeToString()
    state.build()


@when(parsers.parse("I set the expected sequence to {seq:d}"))
def _when_set_sequence(state: _World, seq: int) -> None:
    state.recipe.expected_sequence = seq


@when("I set the command type and payload")
def _when_set_type_and_payload(state: _World) -> None:
    state.recipe.command = (TEST_COMMAND_URL, _test_command())
    state.build()


@when(parsers.parse('I set correlation ID to "{cid}"'))
def _when_set_correlation_id(state: _World, cid: str) -> None:
    state.recipe.correlation_id = cid


@when("I do NOT set the command type")
def _when_not_set_type(state: _World) -> None:
    state.recipe.command = None
    state.recipe.type_url = None
    state.recipe.payload = _test_command().SerializeToString()
    state.build()


@when("I do NOT set the payload")
def _when_not_set_payload(state: _World) -> None:
    state.recipe.command = None
    state.recipe.payload = None
    state.build()


@when(parsers.parse('I build and execute a command for aggregate "{domain}"'))
def _when_build_and_execute(state: _World, domain: str) -> None:
    assert state.client is not None
    state.recipe = _Recipe(
        domain=domain,
        root=uuid.uuid4(),
        command=(TEST_COMMAND_URL, _test_command()),
    )
    state.build()
    state.executed = _apply(state.client, state.recipe).execute()


@when("I use the builder to execute directly:")
def _when_execute_directly(state: _World) -> None:
    assert state.client is not None
    state.recipe = _Recipe(
        domain="orders",
        root=uuid.uuid4(),
        command=(full_type_url(CreateOrder), _create_order()),
    )
    state.executed = _apply(state.client, state.recipe).execute()


@when("I create two commands with different roots")
def _when_create_two_commands(state: _World) -> None:
    assert state.client is not None
    roots = [_root_for("pair-a"), _root_for("pair-b")]
    for root in roots:
        recipe = replace(
            state.recipe, root=root, command=(TEST_COMMAND_URL, _test_command())
        )
        state.built_pair.append(_apply(state.client, recipe).build())
    state.pair_roots = roots


@when(parsers.parse('I call client.command("{domain}", root)'))
def _when_call_command(state: _World, domain: str) -> None:
    state.shortcut_root = _root_for("shortcut-root")
    state.recipe = _Recipe(
        domain=domain,
        root=state.shortcut_root,
        command=(TEST_COMMAND_URL, _test_command()),
    )
    state.build()


@when(parsers.parse('I call client.command_new("{domain}")'))
def _when_call_command_new(state: _World, domain: str) -> None:
    state.recipe = _Recipe(
        domain=domain,
        root=None,
        command=(TEST_COMMAND_URL, _test_command()),
    )
    state.build()


# ---------------------------------------------------------------------------
# Outcomes
# ---------------------------------------------------------------------------


@then(parsers.parse('the built command should have aggregate "{expected}"'))
def _then_domain(state: _World, expected: str) -> None:
    assert state.book().cover.aggregate == expected


@then(parsers.parse('the built command should have root "{expected}"'))
def _then_root(state: _World, expected: str) -> None:
    assert _root_bytes(state.book()) == _root_for(expected).bytes


@then("the built command should have an auto-generated UUID root")
def _then_command_has_auto_root(state: _World) -> None:
    assert state.recipe.root is None, "scenario used command_new"
    assert _root_bytes(state.book()) != bytes(16)


@then("the auto-generated root should be a valid UUID")
def _then_auto_root_is_valid_uuid(state: _World) -> None:
    parsed = uuid.UUID(bytes=_root_bytes(state.book()))
    assert (
        parsed.version == 4
    ), f"command_new must produce UUID v4, got {parsed.version}"


@then(parsers.parse("the built command should have expected sequence {seq:d}"))
def _then_sequence(state: _World, seq: int) -> None:
    handling = state.book().page.client.handling
    assert handling.HasField("expected_sequence"), "no expected sequence was sent"
    assert handling.expected_sequence.sequence == seq


@then("the built command should have no expected sequence")
def _then_no_sequence(state: _World) -> None:
    # The client states none: the command is decided on the current state.
    assert not state.book().page.client.handling.HasField("expected_sequence")


@when("I build a command using fluent chaining:")
def _when_fluent_chain(state: _World) -> None:
    assert state.client is not None
    state.recipe = _Recipe(
        domain="orders",
        root=uuid.uuid4(),
        id="0192f3a4-5b6c-7d8e-9f01-23456789ab03",
        correlation_id="0192f3a4-5b6c-7d8e-9f01-23456789ab02",
        command=(full_type_url(CreateOrder), _create_order()),
        expected_sequence=3,
    )
    state.build()


@then("all chained values should be preserved")
def _then_chained_values(state: _World) -> None:
    book = state.book()
    r = state.recipe
    assert book.cover.aggregate == r.domain
    assert bytes(book.cover.root.value) == r.root.bytes
    assert book.page.command_id.value == uuid.UUID(r.id).bytes
    assert book.page.correlation_id.value == uuid.UUID(r.correlation_id).bytes
    assert book.page.client.handling.expected_sequence.sequence == 3
    assert book.page.payload.type_url == r.command[0]


@then(parsers.parse('the built command should have type URL containing "{needle}"'))
def _then_type_url_contains(state: _World, needle: str) -> None:
    type_url = state.book().page.payload.type_url
    assert needle in type_url, f"type_url: {type_url}"
    assert type_url.startswith("/"), f"type_url: {type_url}"


@then("the built command should have no correlation ID")
def _then_no_correlation(state: _World) -> None:
    assert not state.book().page.HasField("correlation_id")


@then(parsers.parse('the built command should have correlation ID "{expected}"'))
def _then_correlation_id(state: _World, expected: str) -> None:
    assert state.book().page.correlation_id.value == uuid.UUID(expected).bytes


@then("building should fail")
def _then_building_fails(state: _World) -> None:
    assert state.built is None, f"build unexpectedly succeeded: {state.built}"
    assert state.build_error is not None


@then("the error should indicate missing type URL")
def _then_error_missing_type_url(state: _World) -> None:
    assert isinstance(state.build_error, ClientError)
    assert state.build_error.code == codes.COMMAND_TYPE_URL_MISSING


@then("the error should indicate missing payload")
def _then_error_missing_payload(state: _World) -> None:
    assert isinstance(state.build_error, ClientError)
    assert state.build_error.code == codes.COMMAND_PAYLOAD_MISSING


@then("the build should succeed")
def _then_build_succeeds(state: _World) -> None:
    state.book()


@then("the command should be sent to the gateway")
def _then_sent_to_gateway(state: _World) -> None:
    call = state.stub.last_call("Handle")
    assert call is not None, "gateway received Handle"
    sent = call[0]
    built = state.book()
    assert sent == built


@then("the response should be returned")
def _then_response_returned(state: _World) -> None:
    assert state.executed == _canned_response()


@then("the command should be built and executed in one call")
def _then_built_and_executed(state: _World) -> None:
    assert state.executed == _canned_response()
    calls = [c for c in state.stub.calls if c[0] == "Handle"]
    assert len(calls) == 1
    assert calls[0][1].page.payload.type_url == full_type_url(CreateOrder)


@then("each command should have its own root")
def _then_each_command_own_root(state: _World) -> None:
    roots = [_root_bytes(b) for b in state.built_pair]
    assert roots == [r.bytes for r in state.pair_roots]


@then("builder reuse should not cause cross-contamination")
def _then_no_cross_contamination(state: _World) -> None:
    assert len(state.built_pair) == 2
    a, b = state.built_pair
    assert a.cover.aggregate == state.recipe.domain
    assert b.cover.aggregate == state.recipe.domain
    assert a.cover.root != b.cover.root, "each build keeps its own root"


@then("I should receive a CommandBuilder for that aggregate and root")
def _then_receive_builder(state: _World) -> None:
    book = state.book()
    assert book.cover.aggregate == state.recipe.domain
    assert state.shortcut_root is not None
    assert _root_bytes(book) == state.shortcut_root.bytes


@then("I should receive a CommandBuilder for that aggregate and an auto-generated root")
def _then_receive_builder_for_domain_and_root(state: _World) -> None:
    book = state.book()
    assert book.cover.aggregate == state.recipe.domain
    assert uuid.UUID(bytes=_root_bytes(book)).version == 4


# ---------------------------------------------------------------------------
# A message's id (C-2150, C-2151)
# ---------------------------------------------------------------------------

_ID = uuid.UUID("0192f3a4-5b6c-7d8e-9f01-23456789ab05")
_ORDER = uuid.UUID("0192a6b0-0000-7000-8000-000000000001")


def _add_item(client: CommandHandlerClient, id: uuid.UUID | None) -> None:
    builder = client.command("order", _ORDER).with_command(
        "/shop.v1.AddItem", AddItem()
    )
    (builder if id is None else builder.with_id(id)).execute()


def _record(message: Message):
    """How a caller records ``message``, with ``id`` or with none."""

    def record(client: CommandHandlerClient, id: uuid.UUID | None) -> None:
        fact = ReferenceBook()
        fact.cover.aggregate = "order"
        fact.cover.root.CopyFrom(uuid_to_proto(_ORDER))
        fact.page.external.SetInParent()
        fact.page.payload.Pack(message, type_url_prefix="")
        if id is not None:
            fact.page.fact_id.CopyFrom(uuid_to_proto(id))
        client.record(fact)

    return record


_MESSAGES = {
    "an AddItem command": _add_item,
    "a RecordShipmentDispatch fact, whose type marks no parts of an id": _record(
        RecordShipmentDispatch(shipment="s-1")
    ),
    "a RecordPriceSeen fact, whose type marks shop and day as the parts of its id": (
        _record(RecordPriceSeen(shop="north", day=3, cents=250))
    ),
}


def _sent_ids(state: _World) -> list[bytes]:
    pages = [sent.page for _, sent, _ in state.stub.calls]
    return [(p.fact_id if hasattr(p, "fact_id") else p.command_id).value for p in pages]


@given(
    parsers.parse("{message}, and a caller in {language} who names no id for it"),
    target_fixture="message",
)
def _given_no_id(message: str, language: str):
    assert language == "Python", "a row of another language"
    return _MESSAGES[message]


@when("the caller builds and sends it")
def _when_built_and_sent(state: _World, message) -> None:
    try:
        message(state.client, None)
    except ClientError as e:
        state.build_error = e


@then("it is refused where it is built, naming the id, and nothing is sent")
def _then_refused_naming_the_id(state: _World) -> None:
    assert isinstance(state.build_error, ClientError)
    named = {codes.COMMAND_ID_MISSING, codes.FACT_ID_MISSING}
    assert state.build_error.code in named
    assert state.stub.calls == []


@then("it is sent, and carries no id")
def _then_sent_with_no_id_of_its_callers(state: _World) -> None:
    # No id that anyone chose: only the one made from the marked parts, by the
    # rule that every client library makes it by (identity-and-streams.md 3.3,
    # whose example this is).
    assert state.build_error is None
    (sent,) = [request for _, request, _ in state.stub.calls]
    assert sent.page.external.external_id == ""
    made = uuid.UUID("33ecc2df-174d-5372-8d49-102a75d4ef63")
    assert _sent_ids(state) == [made.bytes]


@given(
    parsers.parse("a caller who builds {message} with an id of its own, and sends it"),
    target_fixture="message",
)
def _given_own_id(state: _World, message: str):
    _MESSAGES[message](state.client, _ID)
    return _MESSAGES[message]


@when(
    "the caller sends the same message again, and then builds one anew "
    "with that id and sends it"
)
def _when_sent_again(state: _World, message) -> None:
    method, sent, _ = state.stub.calls[0]
    getattr(state.client, method.lower())(sent)
    message(state.client, _ID)


@then("all three carry the id that the caller named")
def _then_all_three(state: _World) -> None:
    assert _sent_ids(state) == [_ID.bytes] * 3
