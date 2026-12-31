"""Reusable fakes for cucumber step files that exercise real production
clients without opening sockets.

The client-surface tier (``features/client/README.md``) runs the client
objects against the **test backend**: :class:`TestBackend` below, an
in-process fake of the coordinator gRPC services reached through
:class:`FakeChannel`. The remaining pieces are lower-level doubles:

  - :class:`RecordingStub` — a duck-typed stand-in for any of the gRPC
    service stubs (`CommandHandlerCoordinatorServiceStub`,
    `EventQueryServiceStub`, etc.). Records every method call and
    returns canned responses (or raises canned errors) keyed by method
    name. Plug into the production wrapping clients via the new
    `from_stub` / `from_stubs` factories on
    `CommandHandlerClient`, `QueryClient`.

  - :class:`StubRpcError` — a minimal `grpc.RpcError`-quacked exception
    that the wrapping clients can catch and wrap in the production
    `GRPCError` class. Code/details are required so error-classification
    assertions work end-to-end.

"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import grpc
from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
from google.protobuf.any_pb2 import Any as ProtoAny
from google.protobuf.timestamp_pb2 import Timestamp
from google.rpc import error_details_pb2, status_pb2

from angzarr_client import client as client_module
from angzarr_client._pb import (
    CommandBook,
    CommandPage,
    CommandResult,
    Cover,
    EventBook,
    EventMeta,
    EventPage,
    Query,
    Sequence,
)
from angzarr_client.helpers import TYPE_URL_PREFIX
from angzarr_client.proto.io.angzarr.component.v1 import (
    command_handler_pb2 as handler_pb2,
)
from angzarr_client.proto.io.angzarr.transport.distributed.v1 import (
    command_handler_pb2 as coordinator_pb2,
)
from angzarr_client.proto.io.angzarr.v1 import types_pb2


class StubRpcError(grpc.RpcError):
    """Minimal `grpc.RpcError` carrying a code() and details().

    The production code paths (`QueryClient.get_event_book`,
    `CommandHandlerClient.handle`, etc.) catch
    `grpc.RpcError` and wrap it in `GRPCError(e)`. So this stand-in
    must inherit from `grpc.RpcError` and implement the same surface
    (`code()` and `details()`) as the real exception.
    """

    def __init__(
        self,
        code: grpc.StatusCode,
        details: str,
        trailing: tuple[tuple[str, bytes], ...] = (),
    ) -> None:
        super().__init__(details)
        self._code = code
        self._details = details
        self._trailing = trailing

    def code(self) -> grpc.StatusCode:
        return self._code

    def details(self) -> str:
        return self._details

    def trailing_metadata(self) -> tuple[tuple[str, bytes], ...]:
        return self._trailing

    def __str__(self) -> str:
        return self._details


# A canned response can be either a static value or a callable
# (request, **kwargs) -> response, for cases where the response depends
# on what was sent.
CannedResponse = Any | Callable[..., Any]


class RecordingStub:
    """Duck-typed gRPC stub. Records every call; returns canned values.

    Usage::

        stub = RecordingStub()
        stub.responses["GetEventBook"] = EventBook(...)
        stub.errors["Handle"] = StubRpcError(
            grpc.StatusCode.FAILED_PRECONDITION, "stale sequence"
        )
        client = QueryClient.from_stub(stub)
        client.get_event_book(query)
        # → stub.calls == [("GetEventBook", query, {"timeout": None})]

    Methods not pre-registered return ``None`` (the wrapping client
    will then surface a TypeError; explicitly register every method
    you intend to call).
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any, dict[str, Any]]] = []
        self.responses: dict[str, CannedResponse] = {}
        self.errors: dict[str, BaseException] = {}

    def __getattr__(self, name: str) -> Callable[..., Any]:
        # __getattr__ fires only for unset attributes; so once a name
        # is queried, generate a callable that records + dispatches.
        # No need to cache: each access through gRPC stubs is a
        # one-shot method-name lookup.
        def _caller(request: Any = None, /, **kwargs: Any) -> Any:
            self.calls.append((name, request, dict(kwargs)))
            if name in self.errors:
                raise self.errors[name]
            r = self.responses.get(name)
            if callable(r):
                return r(request, **kwargs)
            return r

        return _caller

    def last_call(self, method: str) -> tuple[Any, dict[str, Any]] | None:
        """Return the (request, kwargs) of the last call to ``method``,
        or ``None`` if it was never called."""
        for n, req, kwargs in reversed(self.calls):
            if n == method:
                return (req, kwargs)
        return None

    def call_count(self, method: str) -> int:
        """How many times ``method`` was invoked."""
        return sum(1 for n, _, _ in self.calls if n == method)


# ===========================================================================
# Test backend: in-process fake of the coordinator services
# ===========================================================================
#
# The backend keeps an in-memory event store and a scripted aggregate:
#
# - a command is an ``order.GenericCommand`` payload under any name; it emits
#   one event, named by :func:`event_name_for`, with the command's data;
# - a command whose client Handling sets expected_sequence must name the
#   aggregate's next sequence (STRICT: ABORTED
#   ANGZARR_REASON_EXPECTED_SEQUENCE_MISMATCH otherwise, decision 14.122);
# - a command to an aggregate the backend does not know fails UNAVAILABLE
#   DISTRIBUTED_REASON_COMPONENT_NOT_REGISTERED.

ORDER_PACKAGE = "order"


def _build_order_messages() -> dict[str, type]:
    fdp = descriptor_pb2.FileDescriptorProto(
        name="angzarr_test_backend/order.proto",
        package=ORDER_PACKAGE,
        syntax="proto3",
    )
    F = descriptor_pb2.FieldDescriptorProto
    for name in ("GenericCommand", "GenericEvent"):
        fdp.message_type.add(name=name).field.add(
            name="data", number=1, type=F.TYPE_STRING, label=F.LABEL_OPTIONAL
        )
    pool = descriptor_pool.DescriptorPool()
    pool.Add(fdp)
    return {
        m.name: message_factory.GetMessageClass(
            pool.FindMessageTypeByName(f"{ORDER_PACKAGE}.{m.name}")
        )
        for m in fdp.message_type
    }


_ORDER = _build_order_messages()
GenericCommand = _ORDER["GenericCommand"]
GenericEvent = _ORDER["GenericEvent"]


def order_type_url(name: str) -> str:
    """Type URL of a message ``name`` in the backend's ``order`` package."""
    return f"{TYPE_URL_PREFIX}{ORDER_PACKAGE}.{name}"


def event_name_for(command: str) -> str:
    """Name of the event a command type emits."""
    return {"AddItem": "ItemAdded"}.get(command, f"{command}Done")


def root_for(label: str) -> uuid.UUID:
    """Root for a scenario label: a UUID literal parses as-is, any other
    label maps through uuid5(NAMESPACE_OID, label)."""
    try:
        return uuid.UUID(label)
    except ValueError:
        return uuid.uuid5(uuid.NAMESPACE_OID, label)


# Correlation IDs are UUIDs on the wire (CommandPage.correlation_id,
# EventMeta.correlation_id); scenario labels map to one as roots do.
correlation_for = root_for


def reason_error(code: grpc.StatusCode, reason: str, **args: str) -> StubRpcError:
    """A coordinator's status: its message the reason key, its details the
    ``ErrorInfo`` carrying the key and its args (decision 14.37)."""
    info = error_details_pb2.ErrorInfo(reason=reason, metadata=args)
    status = status_pb2.Status(code=code.value[0], message=reason)
    status.details.add().Pack(info)
    return StubRpcError(
        code, reason, (("grpc-status-details-bin", status.SerializeToString()),)
    )


def cover(domain: str, root_label: str) -> Cover:
    c = Cover(aggregate=domain)
    c.root.value = root_for(root_label).bytes
    return c


def event_any(name: str, data: str) -> ProtoAny:
    return ProtoAny(
        type_url=order_type_url(name), value=GenericEvent(data=data).SerializeToString()
    )


def short_type(any_msg: ProtoAny) -> str:
    """Short type name (``Foo``) of an ``Any``."""
    return any_msg.type_url.rsplit("/", 1)[-1].rsplit(".", 1)[-1]


def event_data(page: EventPage) -> str:
    """``data`` of a backend-emitted event page."""
    return GenericEvent.FromString(page.event.value).data


def page_seq(page: EventPage) -> int:
    """The page's plain sequence in its stream."""
    return page.sequence.sequence


def seq(n: int) -> Sequence:
    """The Sequence of an unsplit event at plain ``n``."""
    return Sequence(sequence=n)


def _now() -> Timestamp:
    ts = Timestamp()
    ts.GetCurrentTime()
    return ts


def _key_of(c: Cover) -> tuple[str, bytes]:
    return (c.aggregate, c.root.value)


def _status(code: grpc.StatusCode, details: str) -> StubRpcError:
    return StubRpcError(code, details)


@dataclass
class _Aggregate:
    cover: Cover
    pages: list[EventPage] = field(default_factory=list)

    def book(self) -> EventBook:
        return EventBook(cover=self.cover, pages=self.pages)

    def append(self, name: str, data: str) -> EventPage:
        page = EventPage(
            event=event_any(name, data),
            sequence=seq(len(self.pages)),
            meta=EventMeta(recorded_at=_now()),
        )
        self.pages.append(page)
        return page


def _command_parts(book: CommandBook) -> tuple[Cover, CommandPage]:
    if not book.HasField("cover"):
        raise _status(grpc.StatusCode.INVALID_ARGUMENT, "missing cover")
    if not book.cover.aggregate:
        raise _status(grpc.StatusCode.INVALID_ARGUMENT, "aggregate is required")
    if not book.HasField("page"):
        raise _status(grpc.StatusCode.INVALID_ARGUMENT, "missing command page")
    return book.cover, book.page


class TestBackend:
    """In-process fake of the coordinator gRPC services.

    Serves ``CommandHandlerCoordinatorService.Handle`` and
    ``EventQueryService.GetEventBook`` to every :class:`FakeChannel` opened
    with :meth:`channel`. Requests and responses cross the channel
    serialized, as they would over the wire.
    """

    __test__ = False  # not a pytest test class

    def __init__(self, endpoint: str = "test-backend:1310") -> None:
        self.endpoint = endpoint
        self._lock = threading.RLock()
        self._store: dict[tuple[str, bytes], _Aggregate] = {}
        self.known_domains: set[str] | None = None
        self.response_delay: float | None = None
        self.rpcs: list[tuple[str, int]] = []
        self.channels: list[FakeChannel] = []
        self._routes: dict[str, tuple[type, Callable[[Any], Any]]] = {
            "/io.angzarr.transport.distributed.v1.CommandHandlerCoordinatorService/Handle": (
                CommandBook,
                self._handle,
            ),
            "/io.angzarr.transport.distributed.v1.EventQueryService/GetEventBook": (
                Query,
                self._get_event_book,
            ),
        }

    # -- connections ------------------------------------------------------

    def channel(self) -> FakeChannel:
        """Open a new connection to this backend."""
        ch = FakeChannel(self, channel_id=len(self.channels))
        self.channels.append(ch)
        return ch

    def open_connections(self) -> int:
        return sum(1 for c in self.channels if not c.closed)

    def rpc_names(self) -> list[str]:
        return [name for name, _ in self.rpcs]

    # -- arrangement ------------------------------------------------------

    def _aggregate(self, c: Cover) -> _Aggregate:
        key = _key_of(c)
        if key not in self._store:
            stored = Cover()
            stored.CopyFrom(c)
            self._store[key] = _Aggregate(cover=stored)
        return self._store[key]

    def seed(self, c: Cover, name: str, count: int) -> None:
        """Append ``count`` events named ``name`` with data ``"<name>-<n>"``."""
        for n in range(count):
            self.seed_event(c, name, f"{name}-{n}")

    def seed_event(self, c: Cover, name: str, data: str) -> None:
        """Append one event with explicit payload data."""
        with self._lock:
            self._aggregate(c).append(name, data)

    # -- dispatch ---------------------------------------------------------

    def invoke(
        self, channel_id: int, path: str, request: Any, timeout: float | None
    ) -> Any:
        if path not in self._routes:
            raise _status(grpc.StatusCode.UNIMPLEMENTED, f"test backend: {path}")
        method = path.rsplit("/", 1)[-1]
        self.rpcs.append((method, channel_id))
        if (
            self.response_delay is not None
            and timeout is not None
            and timeout < self.response_delay
        ):
            raise _status(grpc.StatusCode.DEADLINE_EXCEEDED, "Deadline Exceeded")
        request_cls, handler = self._routes[path]
        return handler(request_cls.FromString(request))

    def _check_domain(self, domain: str) -> None:
        if self.known_domains is not None and domain not in self.known_domains:
            raise reason_error(
                grpc.StatusCode.UNAVAILABLE,
                "DISTRIBUTED_REASON_COMPONENT_NOT_REGISTERED",
                aggregate=domain,
            )

    def _handle(self, book: CommandBook) -> CommandResult:
        c, page = _command_parts(book)
        self._check_domain(c.aggregate)
        with self._lock:
            agg = self._aggregate(c)
            nxt = len(agg.pages)
            handling = page.client.handling
            expected = handling.expected_sequence.sequence
            if handling.HasField("expected_sequence") and expected != nxt:
                raise reason_error(
                    grpc.StatusCode.ABORTED,
                    "ANGZARR_REASON_EXPECTED_SEQUENCE_MISMATCH",
                    expected=str(expected),
                    actual=str(nxt),
                )
            command = GenericCommand.FromString(page.payload.value)
            event = agg.append(event_name_for(short_type(page.payload)), command.data)
            return CommandResult(
                accepted=coordinator_pb2.Accepted(
                    events=EventBook(cover=c, pages=[event]),
                    delivery=types_pb2.DELIVERY_OUTCOME_APPLIED,
                )
            )

    def _get_event_book(self, query: Query) -> EventBook:
        c = query.cover
        if not c.aggregate:
            raise _status(grpc.StatusCode.INVALID_ARGUMENT, "aggregate is required")
        with self._lock:
            return (self._store.get(_key_of(c)) or _Aggregate(cover=c)).book()


class FakeChannel:
    """A ``grpc.Channel`` look-alike that delivers RPCs to a
    :class:`TestBackend` in-process.

    The generated service stubs are built on it unchanged. A channel with
    no backend behaves like one whose endpoint has nothing listening:
    every RPC fails ``UNAVAILABLE``. After :meth:`close`, invoking an RPC
    raises ``ValueError`` exactly as ``grpc.Channel`` does.
    """

    def __init__(self, backend: TestBackend | None, channel_id: int = -1) -> None:
        self._backend = backend
        self.channel_id = channel_id
        self.closed = False

    def _call(
        self, path: str, serializer: Callable, request: Any, timeout: float | None
    ) -> Any:
        if self.closed:
            raise ValueError("Cannot invoke RPC on closed channel!")
        if self._backend is None:
            raise _status(
                grpc.StatusCode.UNAVAILABLE, "failed to connect to all addresses"
            )
        return self._backend.invoke(self.channel_id, path, serializer(request), timeout)

    def unary_unary(
        self, path, request_serializer=None, response_deserializer=None, **_
    ):
        def call(request, timeout=None, metadata=None, **__):
            resp = self._call(path, request_serializer, request, timeout)
            return response_deserializer(resp.SerializeToString())

        return call

    def unary_stream(
        self, path, request_serializer=None, response_deserializer=None, **_
    ):
        def call(request, timeout=None, metadata=None, **__) -> Iterator[Any]:
            resps = self._call(path, request_serializer, request, timeout)
            return iter([response_deserializer(r.SerializeToString()) for r in resps])

        return call

    def stream_unary(self, path, **_):
        def call(*_a, **_k):
            raise _status(grpc.StatusCode.UNIMPLEMENTED, f"test backend: {path}")

        return call

    stream_stream = stream_unary

    def subscribe(self, callback, try_to_connect=False) -> None:
        pass

    def unsubscribe(self, callback) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def handle_request(aggregate: str, message: Any) -> handler_pb2.HandleRequest:
    """The whole of a component's Handle for a stream without history: the
    command, in one message."""
    request = handler_pb2.HandleRequest()
    request.command.command.cover.aggregate = aggregate
    request.command.command.cover.root.value = bytes(16)
    request.command.command.page.payload.Pack(message, type_url_prefix="")
    return request


def route_endpoints(monkeypatch, *backends: TestBackend) -> None:
    """Make the client's endpoint dialing reach the given backends.

    ``connect`` / ``from_env`` / ``for_domain`` resolve an endpoint string
    and hand it to ``angzarr_client.client._create_channel``; this routes
    each backend's ``endpoint`` to a new :class:`FakeChannel` on it and any
    other endpoint to a channel with nothing listening.
    """
    by_endpoint = {b.endpoint: b for b in backends}

    def create_channel(endpoint: str) -> FakeChannel:
        backend = by_endpoint.get(endpoint)
        return backend.channel() if backend is not None else FakeChannel(None)

    monkeypatch.setattr(client_module, "_create_channel", create_channel)
