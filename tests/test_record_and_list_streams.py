"""Facts and stream listing on the coordinator clients:
CommandHandlerClient.record / record_sync over
CommandHandlerCoordinatorService.Record / RecordSync, and
QueryClient.list_streams over EventQueryService.ListStreams
(transport/distributed/v1 command_handler.proto and query.proto).

Why it exists: a client must be able to record a fact (an always-accepted
input from outside the system) and to list streams. Without these, an
application can reach neither RPC through this package. Each method must
send exactly the RPC it names, carry the fact's correlation header, pass
through what the coordinator answers, and turn a gRPC failure into the
client's GRPCError.
"""

from __future__ import annotations

import uuid

import grpc
import pytest

from angzarr_client import CommandHandlerClient, DomainClient, GRPCError, QueryClient
from angzarr_client.helpers import uuid_to_proto
from angzarr_client.proto.io.angzarr.transport.distributed.v1 import (
    command_handler_pb2,
    query_pb2,
)
from angzarr_client.proto.io.angzarr.v1 import types_pb2

_FLOW = uuid.UUID("0190a0b0-0000-7000-8000-000000000002")


def _fact(correlated: bool = True) -> types_pb2.ReferenceBook:
    fact = types_pb2.ReferenceBook()
    fact.cover.aggregate = "ledger"
    fact.page.payload.type_url = "/test.ledger.Deposited"
    fact.page.external.external_id = "bank-ref-1"
    if correlated:
        fact.page.correlation_id.CopyFrom(uuid_to_proto(_FLOW))
    return fact


class _Coordinator:
    """A CommandHandlerCoordinatorService stub recording each call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object, dict]] = []

    def Record(self, fact, timeout=None, metadata=None):
        self.calls.append(("Record", fact, dict(metadata or ())))
        answer = command_handler_pb2.Accepted()
        answer.events.cover.CopyFrom(fact.cover)
        return answer

    def RecordSync(self, request, timeout=None, metadata=None):
        self.calls.append(("RecordSync", request, dict(metadata or ())))
        answer = command_handler_pb2.AcceptedSync()
        for name in request.handlers:
            answer.results.add(handler=name)
        return answer


class _Denied(grpc.RpcError):
    def code(self):
        return grpc.StatusCode.PERMISSION_DENIED

    def details(self):
        return "not allowed"


class _Query:
    """An EventQueryService stub answering ListStreams with ``heads``."""

    def __init__(self, heads, fail: bool = False) -> None:
        self.heads = heads
        self.fail = fail
        self.requests: list[query_pb2.ListStreamsRequest] = []

    def ListStreams(self, request, timeout=None, metadata=None):
        self.requests.append(request)
        if self.fail:
            raise _Denied()
        return iter(self.heads)


def test_record_sends_the_fact_and_answers_what_the_coordinator_accepted():
    coordinator = _Coordinator()
    client = CommandHandlerClient.from_stub(coordinator)
    answer = client.record(_fact())
    [(rpc, sent, metadata)] = coordinator.calls
    assert (rpc, sent) == ("Record", _fact())
    assert metadata == {"x-correlation-id": str(_FLOW)}
    assert answer.events.cover.aggregate == "ledger"


def test_a_fact_without_a_correlation_sends_no_header():
    coordinator = _Coordinator()
    CommandHandlerClient.from_stub(coordinator).record(_fact(correlated=False))
    assert coordinator.calls[0][2] == {}


def test_record_sync_waits_for_the_named_handlers():
    coordinator = _Coordinator()
    client = CommandHandlerClient.from_stub(coordinator)
    answer = client.record_sync(_fact(), handlers=("balances",))
    [(rpc, sent, metadata)] = coordinator.calls
    assert rpc == "RecordSync"
    assert sent == command_handler_pb2.RecordSyncRequest(
        fact=_fact(), handlers=["balances"]
    )
    assert metadata == {"x-correlation-id": str(_FLOW)}
    assert [r.handler for r in answer.results] == ["balances"]


def test_the_domain_client_records_through_its_command_handler():
    coordinator = _Coordinator()
    domain = DomainClient.__new__(DomainClient)
    domain.command_handler = CommandHandlerClient.from_stub(coordinator)
    domain.record(_fact())
    domain.record_sync(_fact(), handlers=("balances",))
    assert [rpc for rpc, _, _ in coordinator.calls] == ["Record", "RecordSync"]
    assert list(coordinator.calls[1][1].handlers) == ["balances"]


@pytest.mark.parametrize(("aggregate", "sent"), [(None, False), ("ledger", True)])
def test_list_streams_drains_the_heads_of_every_or_one_aggregate(aggregate, sent):
    heads = [
        query_pb2.StreamHead(
            cover=types_pb2.Cover(aggregate="ledger", root=uuid_to_proto(_FLOW)),
            last_sequence=types_pb2.Sequence(sequence=at),
        )
        for at in (0, 7)
    ]
    stub = _Query(heads)
    assert QueryClient.from_stub(stub).list_streams(aggregate) == heads
    [request] = stub.requests
    # Unset lists every aggregate's streams: None must not be sent as "".
    assert request.HasField("aggregate") is sent
    assert request.aggregate == (aggregate or "")


def test_a_caller_not_allowed_to_list_is_refused_never_answered_empty():
    with pytest.raises(GRPCError) as refused:
        QueryClient.from_stub(_Query([], fail=True)).list_streams()
    assert refused.value.grpc_code == grpc.StatusCode.PERMISSION_DENIED


def test_the_domain_client_lists_streams_through_its_query_client():
    stub = _Query([query_pb2.StreamHead(cover=types_pb2.Cover(aggregate="ledger"))])
    domain = DomainClient.__new__(DomainClient)
    domain.query = QueryClient.from_stub(stub)
    assert [h.cover.aggregate for h in domain.list_streams("ledger")] == ["ledger"]
    assert stub.requests[0].aggregate == "ledger"
