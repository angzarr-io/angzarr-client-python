"""A client sends and takes a message of any size.

Why it exists: gRPC refuses to receive one over 4 MiB unless told otherwise. A
stream whose history grew past that could be written, and never read again.
"""

from __future__ import annotations

from concurrent import futures

import grpc
import pytest
from google.protobuf.any_pb2 import Any

from angzarr import DomainClient
from angzarr._pb import CommandBook, CommandPage, CommandResult, EventBook, EventPage
from angzarr.proto.io.angzarr.transport.distributed.v1 import (
    command_handler_pb2,
    command_handler_pb2_grpc,
)

LARGE = Any(type_url="/test.Large", value=bytes(10 << 20))


class _Records(command_handler_pb2_grpc.CommandHandlerCoordinatorServiceServicer):
    """Records what a command holds as its event."""

    def Handle(self, request, context):
        book = EventBook(pages=[EventPage(event=request.page.payload)])
        return CommandResult(accepted=command_handler_pb2.Accepted(events=book))


@pytest.fixture
def coordinator():
    options = [
        ("grpc.max_send_message_length", -1),
        ("grpc.max_receive_message_length", -1),
    ]
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=1), options=options)
    command_handler_pb2_grpc.add_CommandHandlerCoordinatorServiceServicer_to_server(
        _Records(), server
    )
    port = server.add_insecure_port("localhost:0")
    server.start()
    yield f"localhost:{port}"
    server.stop(grace=None).wait()


def test_a_message_of_10_mib_goes_out_and_comes_back(coordinator):
    command = CommandBook(page=CommandPage(payload=LARGE))
    with DomainClient.connect(coordinator) as client:
        result = client.command_handler.handle(command, timeout=20)
    assert [page.event for page in result.accepted.events.pages] == [LARGE]
