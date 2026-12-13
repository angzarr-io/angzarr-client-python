"""Step defs for features/client/aggregate_client.feature.

Drives a real :class:`CommandHandlerClient` (commands built with the fluent
:class:`CommandBuilder`) against the test backend
(``_fakes.TestBackend``), and reads history back with a real
:class:`QueryClient`. The expected sequence is the builder's
:meth:`CommandBuilder.with_expected_sequence`, the client's ``Handling``.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import grpc
import pytest
from google.protobuf.timestamp_pb2 import Timestamp
from pytest_bdd import given, parsers, scenarios, then, when

from angzarr_client._pb import CommandResult, CommandSyncResult, EventBook
from angzarr_client.builder import CommandBuilder
from angzarr_client.client import CommandHandlerClient, QueryClient
from angzarr_client.errors import ClientError, GRPCError

from ._fakes import (
    CreateOrder,
    GenericCommand,
    OrderClosed,
    TestBackend,
    correlation_for,
    cover,
    order_type_url,
    page_seq,
    root_for,
    route_endpoints,
    short_type,
)

scenarios("features/client/aggregate_client.feature")


class _TruncatedPayload:
    """A payload whose bytes are not a decodable protobuf message: a
    length-delimited field 1 announcing 5 bytes but carrying 2."""

    def SerializeToString(self) -> bytes:
        return b"\x0a\x05ab"


Outcome = CommandResult | CommandSyncResult | ClientError


@dataclass
class _World:
    backend: TestBackend = field(default_factory=TestBackend)
    client: CommandHandlerClient | None = None
    domain: str = ""
    root: UUID = field(default_factory=uuid4)
    last_sequence: int = 0
    result: Outcome | None = None
    concurrent: list[Outcome] = field(default_factory=list)
    looked_up_sequence: int | None = None
    read_back: EventBook | None = None

    def query_client(self) -> QueryClient:
        return QueryClient.connect(self.backend.endpoint)

    def builder(self, correlation: str | None = None) -> CommandBuilder:
        b = self.client.command(self.domain, self.root)
        return b.with_correlation_id(correlation_for(correlation)) if correlation else b

    def send(
        self,
        builder: CommandBuilder,
        sequence: int | None,
        timeout: float | None = None,
    ) -> Outcome:
        """Build, expect ``sequence`` (Handling.expected_sequence, none when
        None), send."""
        if sequence is not None:
            builder = builder.with_expected_sequence(sequence)
        try:
            return self.client.handle(builder.build(), timeout=timeout)
        except ClientError as e:
            return e

    def send_generic(
        self,
        name: str,
        sequence: int | None,
        count: int = 1,
        correlation: str | None = None,
    ) -> Outcome:
        builder = self.builder(correlation).with_command(
            order_type_url(name), GenericCommand(data=f"{name}-data", count=count)
        )
        return self.send(builder, sequence)

    def send_create(self, customer_id: str, sequence: int) -> Outcome:
        builder = self.builder().with_command(
            order_type_url("CreateOrder"),
            CreateOrder(order_id="o-1", customer_id=customer_id),
        )
        return self.send(builder, sequence)

    def ok(self):
        """The accepted answer (``Accepted`` or ``AcceptedSync``)."""
        assert isinstance(
            self.result, CommandResult | CommandSyncResult
        ), f"command failed: {self.result!r}"
        assert (
            self.result.WhichOneof("answer") == "accepted"
        ), f"command refused: {self.result!r}"
        return self.result.accepted

    def err(self) -> ClientError:
        assert isinstance(
            self.result, ClientError
        ), f"command accepted: {self.result!r}"
        return self.result


def _seqs(book: EventBook) -> list[int]:
    return [page_seq(p) for p in book.pages]


@pytest.fixture
def state(monkeypatch) -> _World:
    world = _World()
    route_endpoints(monkeypatch, world.backend)
    return world


# ---------------------------------------------------------------------------
# Arrangement
# ---------------------------------------------------------------------------


@given("a client connected to the test backend")
def _given_connected(state: _World) -> None:
    state.backend.known_domains = {"orders", "inventory"}
    state.client = CommandHandlerClient.connect(state.backend.endpoint)


@given(parsers.parse('a new root in aggregate "{domain}"'))
def _given_new_root(state: _World, domain: str) -> None:
    state.domain = domain
    state.root = uuid4()
    state.last_sequence = 0


@given(parsers.parse('an aggregate "{domain}" with root "{root}" at sequence {seq:d}'))
def _given_aggregate_at(state: _World, domain: str, root: str, seq: int) -> None:
    state.backend.seed(cover(domain, root), "ItemAdded", seq)
    state.domain = domain
    state.root = root_for(root)
    state.last_sequence = seq


@given(parsers.parse('an aggregate "{domain}" with root "{root}"'))
def _given_aggregate(state: _World, domain: str, root: str) -> None:
    state.domain = domain
    state.root = root_for(root)


@given(parsers.parse('an aggregate "{domain}" with root "{root}" that is closed'))
def _given_closed(state: _World, domain: str, root: str) -> None:
    state.backend.seed(cover(domain, root), "OrderClosed", 1)
    state.domain = domain
    state.root = root_for(root)


@given(parsers.parse('no stream exists for aggregate "{domain}" root "{root}"'))
def _given_no_aggregate(state: _World, domain: str, root: str) -> None:
    assert state.backend.stored_pages(cover(domain, root)) == []
    state.domain = domain
    state.root = root_for(root)


@given(parsers.parse('a projector "{name}" subscribed to the "{domain}" aggregate'))
def _given_projector(state: _World, name: str, domain: str) -> None:
    state.backend.projectors[name] = domain


@given("the aggregate service is unavailable")
def _given_unavailable(state: _World) -> None:
    state.client = CommandHandlerClient.connect("unreachable.invalid:1310")
    state.domain = "orders"
    state.root = uuid4()


@given("the aggregate service does not respond in time")
def _given_slow(state: _World) -> None:
    state.backend.response_delay = 3.0
    state.domain = "orders"
    state.root = uuid4()


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------


@when(parsers.parse('I send a "{name}" command with data "{data}"'))
def _when_send_named_with_data(state: _World, name: str, data: str) -> None:
    assert name == "CreateOrder", "the scripted aggregate creates via CreateOrder"
    state.result = state.send_create(data, state.last_sequence)


@when(parsers.parse('I send an "{name}" command at sequence {seq:d}'))
def _when_send_named_at(state: _World, name: str, seq: int) -> None:
    state.result = state.send_generic(name, seq)


@when(parsers.parse('I send an "{name}" command'))
def _when_send_named(state: _World, name: str) -> None:
    state.result = state.send_generic(name, None)


@when(parsers.parse('I send a command tagged with correlation ID "{cid}"'))
def _when_send_correlated(state: _World, cid: str) -> None:
    state.result = state.send_generic("AddItem", state.last_sequence, correlation=cid)


@when(parsers.parse("I send a command at sequence {seq:d}"))
def _when_send_at(state: _World, seq: int) -> None:
    state.result = state.send_generic("AddItem", seq)


@when(parsers.parse("two commands are sent concurrently at sequence {seq:d}"))
def _when_concurrent(state: _World, seq: int) -> None:
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(state.send_generic, "AddItem", seq) for _ in range(2)]
        state.concurrent = [f.result() for f in futures]


@when(parsers.parse('I look up the current sequence for "{domain}" root "{root}"'))
def _when_lookup(state: _World, domain: str, root: str) -> None:
    book = state.query_client().query(domain, root_for(root)).get_event_book()
    state.looked_up_sequence = book.next_sequence.sequence


@when("I retry the command at that sequence")
def _when_retry(state: _World) -> None:
    assert state.looked_up_sequence is not None
    state.result = state.send_generic("AddItem", state.looked_up_sequence)


def _add_item(state: _World) -> CommandBuilder:
    return state.builder().with_command(
        order_type_url("AddItem"), GenericCommand(data="AddItem-data", count=1)
    )


@when("I send a command with handle_async")
def _when_send_async(state: _World) -> None:
    state.result = state.client.handle_async(_add_item(state).build())


@when(parsers.parse('I send a command with handle_sync naming projector "{name}"'))
def _when_send_sync(state: _World, name: str) -> None:
    state.result = state.client.handle_sync(
        _add_item(state).build(), projectors=(name,)
    )


@when("I send a command with a malformed payload")
def _when_send_malformed(state: _World) -> None:
    builder = state.builder().with_command(
        order_type_url("CreateOrder"),
        _TruncatedPayload(),  # type: ignore[arg-type]
    )
    state.result = state.send(builder, 0)


@when("I send a command missing required fields")
def _when_send_missing_fields(state: _World) -> None:
    state.result = state.send_create("", 0)


@when(parsers.parse('I send a command to aggregate "{domain}"'))
def _when_send_to_domain(state: _World, domain: str) -> None:
    state.domain = domain
    state.root = uuid4()
    state.result = state.send_generic("AddItem", 0)


@when(parsers.parse("I send a command that produces {n:d} events"))
def _when_send_multi(state: _World, n: int) -> None:
    state.result = state.send_generic("AddItem", state.last_sequence, count=n)


@when(parsers.parse('I read back the events for "{domain}" root "{root}"'))
def _when_read_back(state: _World, domain: str, root: str) -> None:
    state.read_back = (
        state.query_client().query(domain, root_for(root)).get_event_book()
    )


@when("I attempt to send a command")
def _when_attempt(state: _World) -> None:
    state.result = state.send_generic("AddItem", 0)


@when("I send a command with a short timeout")
def _when_short_timeout(state: _World) -> None:
    builder = state.builder().with_command(
        order_type_url("AddItem"), GenericCommand(data="slow")
    )
    state.result = state.send(builder, 0, timeout=0.2)


@when(parsers.parse('I send a "{name}" command for root "{root}" at sequence {seq:d}'))
def _when_send_named_for_root(state: _World, name: str, root: str, seq: int) -> None:
    assert name == "CreateOrder", "the scripted aggregate creates via CreateOrder"
    state.root = root_for(root)
    state.result = state.send_create("customer-1", seq)


# ---------------------------------------------------------------------------
# Outcomes
# ---------------------------------------------------------------------------


@then("the call returns without the command's events")
def _then_returns_without_events(state: _World) -> None:
    assert state.result is None, "handle_async answers nothing"


@then("the response returns before any projectors have caught up")
def _then_returns_before_projectors(state: _World) -> None:
    assert state.backend.projector_runs == [], "a projector ran before the answer"
    assert state.backend.stored_pages(cover(state.domain, str(state.root))) == []
    state.backend.drain()
    assert len(state.backend.stored_pages(cover(state.domain, str(state.root)))) == 1


@then(
    parsers.parse(
        'the response carries one projection, from "{name}", '
        "covering the command's events"
    )
)
def _then_one_projection(state: _World, name: str) -> None:
    accepted = state.ok()
    (projection,) = accepted.projections
    assert projection.projector == name
    assert projection.cover == accepted.events.cover
    # Its position follows the command's last event.
    assert projection.next_sequence == accepted.events.next_sequence


@then("the command is accepted")
def _then_accepted(state: _World) -> None:
    assert len(state.ok().events.pages) > 0, "accepted command emitted no events"


@then(parsers.parse('a single "{name}" event is recorded'))
def _then_single_event(state: _World, name: str) -> None:
    book = state.ok().events
    assert len(book.pages) == 1
    assert short_type(book.pages[0].event) == name
    assert len(state.backend.stored_pages(book.cover)) == 1


@then(parsers.parse("the new events continue the history from sequence {seq:d}"))
def _then_continue_from(state: _World, seq: int) -> None:
    assert _seqs(state.ok().events)[0] == seq


@then(parsers.parse('the resulting events carry correlation ID "{cid}"'))
def _then_correlation(state: _World, cid: str) -> None:
    expected = correlation_for(cid).bytes
    pages = state.ok().events.pages
    assert pages and all(p.meta.correlation_id.value == expected for p in pages)


def _assert_mismatch(err: ClientError, reason: str, expected: str, actual: str):
    """ABORTED with ``reason`` and its args: a status, so the caller
    re-reads and decides again (decision 14.122)."""
    assert isinstance(err, GRPCError), err
    assert err.grpc_code == grpc.StatusCode.ABORTED, f"expected ABORTED, got {err!r}"
    assert err.code == reason
    assert dict(err.details) == {"expected": expected, "actual": actual}


@then(
    parsers.parse(
        "the call fails ABORTED with reason {reason}, "
        'expected "{expected}" and actual "{actual}"'
    )
)
def _then_fails_aborted(state: _World, reason: str, expected: str, actual: str):
    _assert_mismatch(state.err(), reason, expected, actual)


@then(
    parsers.parse(
        "the call succeeds with the command refused, "
        "carrying the typed refusal {refusal}"
    )
)
def _then_refused_typed(state: _World, refusal: str) -> None:
    # A refusal is the business's answer: OK, never a status (14.124).
    result = state.result
    assert isinstance(result, CommandResult), result
    assert result.WhichOneof("answer") == "refused"
    assert refusal == "OrderClosed"
    assert result.refused.Is(OrderClosed.DESCRIPTOR)


@then("no event is recorded")
def _then_no_event(state: _World) -> None:
    # Only the seeded OrderClosed is in the stream.
    stored = state.backend.stored_pages(cover(state.domain, str(state.root)))
    assert [short_type(p.event) for p in stored] == ["OrderClosed"]


@then("one command is accepted")
def _then_one_accepted(state: _World) -> None:
    accepted = [r for r in state.concurrent if isinstance(r, CommandResult)]
    assert len(accepted) == 1, state.concurrent


@then(
    parsers.parse(
        "the other fails ABORTED with reason {reason}, "
        'expected "{expected}" and actual "{actual}"'
    )
)
def _then_other_fails(state: _World, reason: str, expected: str, actual: str):
    failed = [r for r in state.concurrent if isinstance(r, ClientError)]
    assert len(failed) == 1, state.concurrent
    _assert_mismatch(failed[0], reason, expected, actual)


@then("the command is refused as invalid")
def _then_refused_invalid(state: _World) -> None:
    err = state.err()
    assert err.is_invalid_argument(), f"expected INVALID_ARGUMENT, got {err!r}"


@then("the refusal names the missing field")
def _then_names_field(state: _World) -> None:
    err = state.err()
    assert isinstance(err, GRPCError)
    assert "customer_id" in err.grpc_details, err.grpc_details


@then("the command is refused because the aggregate is unknown")
def _then_unknown_aggregate(state: _World) -> None:
    # The coordinator holds no component for it (a distributed
    # coordinator's DISTRIBUTED_REASON_COMPONENT_NOT_REGISTERED).
    err = state.err()
    assert isinstance(err, GRPCError), err
    assert err.code == "DISTRIBUTED_REASON_COMPONENT_NOT_REGISTERED"
    assert dict(err.details) == {"aggregate": state.domain}


@then(parsers.parse("{n:d} events are recorded"))
def _then_n_recorded(state: _World, n: int) -> None:
    book = state.ok().events
    assert len(book.pages) == n
    assert len(state.backend.stored_pages(book.cover)) == n


@then(parsers.parse("the events occupy consecutive sequences starting at {start:d}"))
def _then_consecutive(state: _World, start: int) -> None:
    seqs = _seqs(state.ok().events)
    assert seqs == list(range(start, start + len(seqs)))


@then(parsers.parse("either all {n:d} events are present or none of them are"))
def _then_atomic(state: _World, n: int) -> None:
    assert state.read_back is not None
    read = len(state.read_back.pages)
    assert read in (n, 0), f"partial write: {read} of {n}"


@then("the call fails because the service cannot be reached")
def _then_unreachable(state: _World) -> None:
    err = state.err()
    assert err.is_connection_error(), f"expected connection error, got {err!r}"


@then("the call fails because the deadline was exceeded")
def _then_deadline(state: _World) -> None:
    err = state.err()
    assert isinstance(err, GRPCError)
    assert err.grpc_code == grpc.StatusCode.DEADLINE_EXCEEDED


@then(parsers.parse("the failure is {status} with reason {reason} and arg {arg}"))
def _then_failure_keyed(state: _World, status: str, reason: str, arg: str) -> None:
    # Decision 14.156: the client's own timeout reads as a server's cut
    # does, keyed, its one arg the instant the caller's deadline fell
    # (RFC 3339 in UTC, a trailing Z).
    err = state.err()
    assert isinstance(err, GRPCError), err
    assert err.grpc_code == grpc.StatusCode[status]
    assert err.code == reason
    assert set(err.details) == {arg}
    fell = Timestamp()
    fell.FromJsonString(err.details[arg])
    assert err.details[arg].endswith("Z"), err.details[arg]


@then("the aggregate now exists with one event")
def _then_exists_one(state: _World) -> None:
    book = state.query_client().query(state.domain, state.root).get_event_book()
    assert len(book.pages) == 1
    assert book.next_sequence.sequence == 1
