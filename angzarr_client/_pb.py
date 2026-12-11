"""The angzarr framework message types and coordinator stubs this package
uses, gathered from the generated modules: core's messages
(``angzarr_client.proto.io.angzarr.v1``), and the distributed transport's
coordinator and query services with their messages
(``angzarr_client.proto.io.angzarr.transport.distributed.v1``; decision
14.64)."""

from .proto.io.angzarr.transport.distributed.v1.command_handler_pb2 import (
    CommandResult,
    CommandSyncResult,
    HandleSyncRequest,
)
from .proto.io.angzarr.transport.distributed.v1.command_handler_pb2_grpc import (
    CommandHandlerCoordinatorServiceStub,
)
from .proto.io.angzarr.transport.distributed.v1.query_pb2 import (
    CorrelationQuery,
    Query,
    SequenceRange,
    TemporalQuery,
)
from .proto.io.angzarr.transport.distributed.v1.query_pb2_grpc import (
    EventQueryServiceStub,
)
from .proto.io.angzarr.v1.types_pb2 import (
    UUID,
    ClientProvenance,
    CommandBook,
    CommandPage,
    Cover,
    EventBook,
    EventMeta,
    EventPage,
    Projection,
    Sequence,
    Snapshot,
)

__all__ = [
    "UUID",
    "ClientProvenance",
    "CommandBook",
    "CommandHandlerCoordinatorServiceStub",
    "CommandPage",
    "CommandResult",
    "CommandSyncResult",
    "CorrelationQuery",
    "Cover",
    "EventBook",
    "EventMeta",
    "EventPage",
    "EventQueryServiceStub",
    "HandleSyncRequest",
    "Projection",
    "Query",
    "Sequence",
    "SequenceRange",
    "Snapshot",
    "TemporalQuery",
]
