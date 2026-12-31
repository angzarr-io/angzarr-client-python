"""Step defs for features/client/query_client.feature.

Drives a real :class:`QueryClient` (through the fluent
:class:`QueryBuilder`) against the test backend (``_fakes.TestBackend``).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from angzarr_client._pb import EventBook
from angzarr_client.client import QueryClient
from angzarr_client.errors import ClientError, GRPCError

from ._fakes import (
    TestBackend,
    cover,
    event_data,
    root_for,
    route_endpoints,
    short_type,
)

scenarios("features/client/query_client.feature")


@dataclass
class _World:
    backend: TestBackend = field(default_factory=TestBackend)
    client: QueryClient | None = None
    book: EventBook | ClientError | None = None

    def ok(self) -> EventBook:
        assert isinstance(self.book, EventBook), f"query failed: {self.book!r}"
        return self.book

    def err(self) -> ClientError:
        assert isinstance(self.book, ClientError), f"query succeeded: {self.book!r}"
        return self.book

    def fetch(self, builder) -> None:
        try:
            self.book = builder.get_event_book()
        except ClientError as e:
            self.book = e


@pytest.fixture
def state(monkeypatch) -> _World:
    world = _World()
    route_endpoints(monkeypatch, world.backend)
    return world


# ---------------------------------------------------------------------------
# Arrangement
# ---------------------------------------------------------------------------


@given("a query surface available")
def _given_surface(state: _World) -> None:
    state.client = QueryClient.connect(state.backend.endpoint)


@given(
    parsers.parse(
        'an aggregate "{domain}" with root "{root}" has event "{name}" with data "{data}"'
    )
)
def _given_event_with_data(
    state: _World, domain: str, root: str, name: str, data: str
) -> None:
    state.backend.seed_event(cover(domain, root), name, data)


@given(
    parsers.parse(
        'an aggregate "{domain}" with root "{root}" has a snapshot at sequence '
        "{snap:d} and {n:d} events"
    )
)
def _given_snapshot(state: _World, domain: str, root: str, snap: int, n: int) -> None:
    state.backend.seed(cover(domain, root), "ItemAdded", n)


@given("the query service is unavailable")
def _given_unavailable(state: _World) -> None:
    state.client = QueryClient.connect("unreachable.invalid:1310")


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------


@when(parsers.parse('I query events for "{domain}" root "{root}"'))
def _when_query(state: _World, domain: str, root: str) -> None:
    state.fetch(state.client.query(domain, root_for(root)))


@when("I query events with empty aggregate")
def _when_query_empty_domain(state: _World) -> None:
    state.fetch(state.client.query("", root_for("any")))


@when("I attempt to query events")
def _when_attempt(state: _World) -> None:
    state.fetch(state.client.query("orders", root_for("any")))


# ---------------------------------------------------------------------------
# Outcomes
# ---------------------------------------------------------------------------


@then(parsers.parse('the first event has type "{name}"'))
def _then_first_type(state: _World, name: str) -> None:
    assert short_type(state.ok().pages[0].event) == name


@then(parsers.parse('the first event has payload "{data}"'))
def _then_first_payload(state: _World, data: str) -> None:
    assert event_data(state.ok().pages[0]) == data


@then(parsers.parse("the result carries a snapshot taken at sequence {seq:d}"))
def _then_snapshot(state: _World, seq: int) -> None:
    book = state.ok()
    assert book.HasField("snapshot")
    assert book.snapshot.sequence.sequence == seq


@then("the query is refused because an aggregate is required")
def _then_aggregate_required(state: _World) -> None:
    err = state.err()
    assert err.is_invalid_argument(), f"expected INVALID_ARGUMENT, got {err!r}"
    assert isinstance(err, GRPCError)
    assert "aggregate" in err.grpc_details, err.grpc_details


@then("the query fails because the backend is unreachable")
def _then_unreachable(state: _World) -> None:
    err = state.err()
    assert err.is_connection_error(), f"expected connection error, got {err!r}"
