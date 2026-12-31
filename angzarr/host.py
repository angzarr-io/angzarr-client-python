"""ComponentHost: serves the one component registered with the router
binding over gRPC, next to the gRPC health service.

One business process hosts exactly one component (an aggregate, policy,
projector or reactor) for its one coordinator; a second registration
is not hosted, and the host refuses to start, naming both
(``ANGZARR_REASON_DUPLICATE_COMPONENT``). The host knows framework concepts
only. An application registers its component (a generated
``new_<component>_dispatch(handler)`` table, or a hand-built one) and,
optionally, its own gRPC services; the host exposes:

- ``ComponentService``: Describe, answered with the ComponentDescriptor
  generated for the component, given with it, unchanged (decision 14.42).
  The coordinator pulls it and checks it; the host never calls its
  coordinator and checks no descriptor. The component carries the
  binary's build version, given as ``ComponentHost(program_version=...)``;
- the component's kind service (``io.angzarr.component.v1``, decision
  14.118): ``CommandHandlerService`` (an aggregate: Handle a command,
  Record a fact; decision 14.121), ``PolicyService`` (React and
  HandleRefusal), ``ProjectorService`` (Project) or ``ReactorService`` (Verdict,
  React and HandleRefusal).

What a call hands over comes in pieces, each its own message of the call's
stream (docs/design/handler-contract.md section 9). A command's or a fact's are
gathered, then handled; an event for a policy, a projector or an upcaster is
answered as it comes, before the next is sent. A message has no size limit
here: the coordinator holds what it sends and takes to its own.

An upcaster is its component's sidecar, a process of its own (decision
14.39): a host given only an upcaster (an
:class:`angzarr.router.UpcasterDispatch`) serves ``UpcasterService``
over its rules, ``ComponentService`` and health, and nothing else. Its
Describe answers the descriptor's upcaster arm (decision 14.155;
angzarr-project ``docs/design/upcasting.md`` §8), which the host builds
from the rules registered with it when it starts, naming the component the
upcaster is part of under the host's ``program_version``; business code never
writes it. A host given a component and an upcaster refuses to start
(``ANGZARR_REASON_UPCASTER_WITH_COMPONENT``).

Dispatch is the router's. A coded failure from the router travels as its
gRPC status, a key and an argument map, never text (decision 14.37): the
status message is the error's code, and the ``grpc-status-details-bin``
trailer carries a ``google.rpc.Status`` whose ``ErrorInfo`` has the code as
its reason and the args as its metadata, and beside it the typed error itself
(``DiagnosticList``). Its status, its key and every arg's name always arrive: an
arg too long for the headers it travels in is cut, the longest first, and the
whole text is in the log. Any other exception is a crash, ``sys.exit()``, an
interrupt and a cancellation in a handler among them, UNAVAILABLE
``ANGZARR_REASON_UNHANDLED_HANDLER_ERROR`` with cause
``ANGZARR_REASON_HANDLER_PANICKED``; its text goes to the host's log only.

Health is asked under two names and overall (:mod:`angzarr.readiness`),
all registered before the server serves. Readiness, the overall server and
every served service report ``NOT_SERVING`` until the readiness supervisor has
seen the server listening, and again once shutdown begins; in-flight calls then
complete within the grace period, and liveness, ``SERVING`` until then, ends. A
handler still running after it is given up: the process ends without it. A
Unix-socket host removes its socket file on shutdown.

A coordinator that watches a component over a network pings it while a call is
open (docs/design/liveness.md section 3), so the server permits a ping every 30
seconds, a third under the 45 between two of the coordinator's.

The host runs its asyncio gRPC server on a private event-loop thread, so it
is used from ordinary synchronous code: ``start()`` / ``stop()``, or
``run()`` to serve until SIGTERM / SIGINT.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent import futures
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING

import grpc
from grpc_health.v1 import health_pb2, health_pb2_grpc
from grpc_health.v1.health import aio as health_aio

from . import _log_fields as log_fields
from . import readiness
from ._stop_signals import StopSignals
from .error_codes import codes
from .errors import ClientError

# The services are the component contract's (io.angzarr.component.v1;
# decision 14.64); their messages, and the keys, core's.
from .proto.io.angzarr.component.v1 import (
    command_handler_pb2,
    command_handler_pb2_grpc,
    component_pb2,
    component_pb2_grpc,
    policy_pb2,
    policy_pb2_grpc,
    projector_pb2,
    projector_pb2_grpc,
    reactor_pb2,
    reactor_pb2_grpc,
    upcaster_pb2,
    upcaster_pb2_grpc,
)
from .proto.io.angzarr.v1 import reason_args
from .readiness import (
    LIVENESS_SERVICE,
    READINESS_SERVICE,
    Probe,
    TransportProbe,
    TransportSignal,
)
from .server import get_transport_config

if TYPE_CHECKING:
    from typing import Self

    from .router import UpcasterDispatch

_log = logging.getLogger(__name__)

_SERVING = health_pb2.HealthCheckResponse.SERVING
_NOT_SERVING = health_pb2.HealthCheckResponse.NOT_SERVING
_STATUS_DETAILS_KEY = "grpc-status-details-bin"
_STATUS_BY_CODE = {status.value[0]: status for status in grpc.StatusCode}

# How often a coordinator may ping this server, in milliseconds.
_PERMITTED_PING_MS = 30_000

# How long past the grace the end of a process may take to write out what is
# logged and printed, in seconds.
_WRITE_OUT = 1.0


def _thread(name: str, target: Callable[[], None]) -> None:
    threading.Thread(target=target, name=name, daemon=True).start()


def _write_out(*first: Callable[[], None]) -> None:
    for step in (*first, sys.stdout.flush, sys.stderr.flush):
        with contextlib.suppress(Exception):
            step()


_SERVER_OPTIONS = (
    ("grpc.max_send_message_length", -1),
    ("grpc.max_receive_message_length", -1),
    ("grpc.keepalive_permit_without_calls", 1),
    ("grpc.http2.min_ping_interval_without_data_ms", _PERMITTED_PING_MS),
    ("grpc.http2.min_recv_ping_interval_without_data_ms", _PERMITTED_PING_MS),
)

COMMAND_HANDLER_SERVICE = command_handler_pb2.DESCRIPTOR.services_by_name[
    "CommandHandlerService"
].full_name
COMPONENT_SERVICE = component_pb2.DESCRIPTOR.services_by_name[
    "ComponentService"
].full_name
POLICY_SERVICE = policy_pb2.DESCRIPTOR.services_by_name["PolicyService"].full_name
PROJECTOR_SERVICE = projector_pb2.DESCRIPTOR.services_by_name[
    "ProjectorService"
].full_name
REACTOR_SERVICE = reactor_pb2.DESCRIPTOR.services_by_name["ReactorService"].full_name
UPCASTER_SERVICE = upcaster_pb2.DESCRIPTOR.services_by_name["UpcasterService"].full_name

#: The framework services a host can serve; anything else it serves is an
#: application service registered with :meth:`ComponentHost.add_service`.
FRAMEWORK_SERVICES = (
    COMPONENT_SERVICE,
    COMMAND_HANDLER_SERVICE,
    POLICY_SERVICE,
    PROJECTOR_SERVICE,
    REACTOR_SERVICE,
    UPCASTER_SERVICE,
)


class ConfigurationError(ClientError):
    """The host cannot start as configured."""


def grpc_status_code(code: int) -> grpc.StatusCode:
    """The ``grpc.StatusCode`` for a numeric gRPC code (INTERNAL when unknown)."""
    return _STATUS_BY_CODE.get(int(code), grpc.StatusCode.INTERNAL)


def _printable(text: str) -> str:
    """``text`` as any stream takes it: what is no valid UTF-8 escaped."""
    return text.encode(errors="backslashreplace").decode()


@dataclass
class _Service:
    name: str
    add_to_server: Callable
    servicer: object


class _Dispatcher:
    """Runs blocking router dispatch on the host's worker pool and reports
    failures as gRPC statuses."""

    def __init__(self, executor: ThreadPoolExecutor) -> None:
        self._executor = executor
        # What the pool runs or is to run, whether or not its caller waits.
        self._running: set[futures.Future] = set()

    def end(self, timeout: float) -> bool:
        """Take nothing more, and give the handlers still at work ``timeout``
        seconds: whether all have returned. One that has not cannot be
        stopped, and keeps its thread."""
        self._executor.shutdown(wait=False, cancel_futures=True)
        return self.at_rest(timeout)

    def at_rest(self, timeout: float) -> bool:
        """Whether all handlers at work return within ``timeout`` seconds."""
        return not futures.wait(set(self._running), timeout).not_done

    async def call(self, context, fn: Callable, request):
        """``fn(request)`` on the pool, its failure the call's."""
        try:
            work = self._executor.submit(self._kept_in, fn, request)
            self._running.add(work)
            work.add_done_callback(self._running.discard)
            return await asyncio.wrap_future(work)
        except Exception as exc:  # noqa: BLE001 - every failure is answered, coded
            await self._abort(context, exc)

    def _kept_in(self, fn: Callable, request):
        """``fn(request)``, on the pool's thread, where every way out of it is
        the handler's own. An exit, an interrupt or a cancellation is answered
        as a crash here: let through, the event loop would take it as its own,
        and end or leave the call unanswered."""
        try:
            return fn(request)
        except futures.CancelledError as exc:
            raise self._crashed(exc) from None
        except Exception:
            raise
        except BaseException as exc:  # noqa: BLE001 - a handler's exit is its crash
            raise self._crashed(exc) from None

    def _crashed(self, escaped: BaseException) -> Exception:
        """What a crash is answered as; what escaped stays in the log."""
        from .router.errors import panicked

        _log.error("dispatch_failed", exc_info=escaped)
        return panicked()

    async def gathered(self, context, requests, dispatch: Callable):
        """``dispatch`` of a whole stream, answered once: a command's or a
        fact's."""
        parts = [part async for part in requests]
        return await self.call(context, dispatch, parts)

    async def each(self, context, requests, answer: Callable):
        """``answer`` of each message of a stream as it comes, before the next
        is taken; a message it answers None is not answered."""
        async for request in requests:
            response = await self.call(context, answer, request)
            if response is not None:
                yield response

    async def _abort(self, context, exc: Exception) -> None:
        """End the call with ``exc``, made to fit what a status travels in; what
        is not said there is in the log. One that is not coded is a
        crash of the transport edge's own, answered as any crash."""
        from ._status_fit import fitted
        from .router import CodedError

        failure = exc if isinstance(exc, CodedError) else self._crashed(exc)
        status, whole = fitted(failure)
        if not whole:
            _log.error(
                "error_shortened",
                extra={
                    log_fields.ERROR_TYPE: failure.code,
                    log_fields.EXCEPTION_MESSAGE: _printable(str(failure)),
                },
            )
        details = status.SerializeToString()
        context.set_trailing_metadata(((_STATUS_DETAILS_KEY, details),))
        await context.abort(grpc_status_code(failure.grpc), status.message)


def _each_event(dispatch: Callable) -> Callable:
    """``dispatch`` of each event of one stream, whose cover comes first."""
    from .router import Delivery

    delivery = Delivery()

    def answer(request):
        event = delivery.take(request)
        return None if event is None else dispatch(event)

    return answer


class _CommandHandlerServicer(command_handler_pb2_grpc.CommandHandlerServiceServicer):
    def __init__(self, router, dispatcher: _Dispatcher) -> None:
        self._router = router
        self._dispatcher = dispatcher

    async def Handle(self, request_iterator, context):
        from .router import HandleCall

        return await self._dispatcher.gathered(
            context,
            request_iterator,
            lambda parts: self._router.dispatch_handle(HandleCall.gathered(parts)),
        )

    async def Record(self, request_iterator, context):
        from .router import RecordCall

        return await self._dispatcher.gathered(
            context,
            request_iterator,
            lambda parts: self._router.dispatch_record(RecordCall.gathered(parts)),
        )


class _ComponentServicer(component_pb2_grpc.ComponentServiceServicer):
    def __init__(self, descriptor) -> None:
        self._descriptor = descriptor

    async def Describe(self, request, context):
        return self._descriptor


class _PolicyServicer(policy_pb2_grpc.PolicyServiceServicer):
    def __init__(self, router, dispatcher: _Dispatcher) -> None:
        self._router = router
        self._dispatcher = dispatcher

    async def React(self, request_iterator, context):
        answer = _each_event(self._router.dispatch_react)
        async for response in self._dispatcher.each(context, request_iterator, answer):
            yield response

    async def HandleRefusal(self, request_iterator, context):
        from .router.calls import one_message

        return await self._dispatcher.gathered(
            context,
            request_iterator,
            lambda parts: self._router.dispatch_handle_refusal(one_message(parts)),
        )


class _ProjectorServicer(projector_pb2_grpc.ProjectorServiceServicer):
    def __init__(self, router, dispatcher: _Dispatcher) -> None:
        self._router = router
        self._dispatcher = dispatcher

    async def Project(self, request_iterator, context):
        answer = _each_event(self._router.dispatch_project)
        async for response in self._dispatcher.each(context, request_iterator, answer):
            yield response


class _ReactorServicer(reactor_pb2_grpc.ReactorServiceServicer):
    def __init__(self, router, dispatcher: _Dispatcher) -> None:
        self._router = router
        self._dispatcher = dispatcher

    async def _one(self, context, requests, dispatch: Callable):
        """``dispatch`` of the one message of a stream."""
        from .router.calls import one_message

        return await self._dispatcher.gathered(
            context, requests, lambda parts: dispatch(one_message(parts))
        )

    async def Verdict(self, request_iterator, context):
        dispatch = self._router.dispatch_reactor_verdict
        return await self._one(context, request_iterator, dispatch)

    async def React(self, request_iterator, context):
        dispatch = self._router.dispatch_reactor_react
        return await self._one(context, request_iterator, dispatch)

    async def HandleRefusal(self, request_iterator, context):
        dispatch = self._router.dispatch_reactor_handle_refusal
        return await self._one(context, request_iterator, dispatch)


class _UpcasterServicer(upcaster_pb2_grpc.UpcasterServiceServicer):
    def __init__(self, upcaster: UpcasterDispatch, dispatcher: _Dispatcher) -> None:
        self._upcaster = upcaster
        self._dispatcher = dispatcher

    async def Upcast(self, request_iterator, context):
        async for response in self._dispatcher.each(
            context, request_iterator, self._upcaster.answer
        ):
            yield response


class _RecordingHealth(health_aio.HealthServicer):
    """The aio health servicer, remembering every status published per
    service name in order."""

    def __init__(self) -> None:
        super().__init__()
        self.history: dict[str, list[int]] = {}

    async def set(self, service, status):
        self.history.setdefault(service, []).append(status)
        await super().set(service, status)


class ComponentHost:
    """Serves the one component registered on a router over gRPC.

    ``router`` defaults to a new :class:`angzarr.router.Router`, which
    the host then closes on :meth:`stop`. ``max_workers`` bounds concurrent
    dispatches (router dispatch blocks on handler code). ``program_version`` is the business binary's full build version
    (``__version__`` from the module ``versionator output emit python``
    writes): it is stamped on the hosted table unless it declares its own,
    so every answer and the component's description carry it. The
    coordinator judges the description (decision 14.42).
    """

    def __init__(
        self,
        router=None,
        *,
        program_version: str = "",
        max_workers: int = 16,
    ) -> None:
        if router is None:
            from .router import Router

            router = Router()
            self._owns_router = True
        else:
            self._owns_router = False
        self.router = router
        self.program_version = program_version
        self._max_workers = max_workers
        # The one component's kind service, once registered.
        self._kind: str | None = None
        #: What Describe answers: the hosted component's generated
        #: ComponentDescriptor, unchanged, or an upcaster sidecar's, built
        #: from its rules when the host starts; None before either.
        self.descriptor = None
        self._component_name: str | None = None
        self._dispatcher: _Dispatcher | None = None
        # Whether a handler outlived the grace of the stop.
        self._outlived = False
        # Components registered after the first: never hosted; start()
        # refuses while any is.
        self._refused: list[str] = []
        self._upcaster: UpcasterDispatch | None = None
        self._upcaster_component = ""
        self._app_services: list[_Service] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._server: grpc.aio.Server | None = None
        self._health: _RecordingHealth | None = None
        self._supervisor: asyncio.Task | None = None
        self._socket_path: str | None = None
        self._stopped = threading.Event()
        self.address = ""

    # --- registration --------------------------------------------------

    def add_aggregate(self, dispatch, descriptor) -> ComponentHost:
        """Register an aggregate's dispatch table and its descriptor; serves
        CommandHandlerService."""
        return self._add(dispatch, descriptor, "aggregate", COMMAND_HANDLER_SERVICE)

    def add_policy(self, dispatch, descriptor) -> ComponentHost:
        """Register a policy's dispatch table and its descriptor; serves
        PolicyService."""
        return self._add(dispatch, descriptor, "policy", POLICY_SERVICE)

    def add_projector(self, dispatch, descriptor) -> ComponentHost:
        """Register a projector's dispatch table and its descriptor; serves
        ProjectorService."""
        return self._add(dispatch, descriptor, "projector", PROJECTOR_SERVICE)

    def add_reactor(self, dispatch, descriptor) -> ComponentHost:
        """Register a reactor's dispatch table and its descriptor; serves
        ReactorService."""
        return self._add(dispatch, descriptor, "reactor", REACTOR_SERVICE)

    def _add(self, dispatch, descriptor, kind: str, service: str) -> ComponentHost:
        """Register the host's one component: ``descriptor`` is the
        ComponentDescriptor generated for it, which Describe answers
        unchanged (decision 14.42). The coordinator checks it (its rules
        version against every answer's, its kind's required fields); the
        host does not."""
        if self._claim(dispatch):
            getattr(self.router, f"register_{kind}")(self._versioned(dispatch))
            self._kind = service
            self.descriptor = descriptor
        return self

    def _claim(self, dispatch) -> bool:
        """Whether ``dispatch`` is the host's one component. A second is not
        hosted: it is remembered, and :meth:`start` refuses, naming both
        (a host serves exactly one component)."""
        name = getattr(dispatch, "name", "")
        if self._component_name is None:
            self._component_name = name
            return True
        self._refused.append(name)
        return False

    def _versioned(self, dispatch):
        """``dispatch`` with the host's build version, unless it declares
        its own."""
        if self.program_version and not getattr(dispatch, "program_version", ""):
            dispatch.program_version = self.program_version
        return dispatch

    def add_upcaster(self, upcaster: UpcasterDispatch, component: str) -> ComponentHost:
        """Serve ``upcaster``'s rules: the host is the upcaster sidecar of
        the component named ``component`` (decision 14.39), serving
        UpcasterService over the rules, ComponentService and health only.
        Describe answers the upcaster arm the host builds from the rules
        registered by the time it starts
        (:meth:`~angzarr.router.UpcasterDispatch.descriptor`, under
        the host's ``program_version``; decision 14.155). Its component's
        coordinator calls it; a host given a component too refuses to start
        (``ANGZARR_REASON_UPCASTER_WITH_COMPONENT``)."""
        self._upcaster = upcaster
        self._upcaster_component = component
        return self

    def add_service(
        self, add_to_server: Callable, servicer: object, name: str
    ) -> ComponentHost:
        """Serve an application gRPC service: ``add_to_server(servicer,
        server)`` registers it (a generated ``add_<Service>Servicer_to_server``,
        or any callable taking the servicer and the server); ``name`` is its
        fully-qualified service name, reported by the health service."""
        if not name:
            raise ConfigurationError(codes.HOST_SERVICE_UNNAMED)
        self._app_services.append(_Service(name, add_to_server, servicer))
        return self

    @property
    def services(self) -> list[str]:
        """The full names of every service the host serves (health excepted)."""
        served = set()
        if self._kind is not None:
            served |= {COMPONENT_SERVICE, self._kind}
        if self._upcaster is not None:
            served |= {COMPONENT_SERVICE, UPCASTER_SERVICE}
        framework = [name for name in FRAMEWORK_SERVICES if name in served]
        return framework + [s.name for s in self._app_services]

    # --- lifecycle -----------------------------------------------------

    def start(self, address: str | None = None) -> str:
        """Start serving and return the bound address. ``address`` defaults
        to the transport the environment selects
        (:func:`angzarr.server.get_transport_config`); a TCP port of 0
        binds a free port, reflected in the returned address."""
        if self._kind is not None and self._upcaster is not None:
            raise ConfigurationError(
                codes.ANGZARR_REASON_UPCASTER_WITH_COMPONENT,
                details={reason_args.COMPONENT: self._component_name},
            )
        if self._kind is None and self._upcaster is None:
            raise ConfigurationError(codes.ANGZARR_REASON_NO_COMPONENTS_REGISTERED)
        if self._refused:
            raise ConfigurationError(
                codes.ANGZARR_REASON_DUPLICATE_COMPONENT,
                details={
                    reason_args.REGISTERED: self._component_name,
                    reason_args.REFUSED: ", ".join(self._refused),
                },
            )
        if self._thread is not None:
            raise ConfigurationError(codes.HOST_ALREADY_STARTED)
        if self._upcaster is not None:
            self.descriptor = self._upcaster.descriptor(
                self._upcaster_component, self.program_version
            )
        if address is None:
            _transport, address = get_transport_config()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, name="angzarr-component-host", daemon=True
        )
        self._thread.start()
        try:
            self.address = asyncio.run_coroutine_threadsafe(
                self._start(address), self._loop
            ).result()
        except BaseException:
            self._shutdown_loop()
            raise
        return self.address

    def stop(self, grace: float | None = 5.0) -> None:
        """Stop serving: readiness and all that follow it turn NOT_SERVING,
        new calls are refused, in-flight calls complete within ``grace``
        seconds, then liveness ends, a Unix socket file is removed and an owned
        router is closed. A handler still running then is left behind on its
        thread, which Python waits for when it exits: :meth:`run` and
        :func:`~angzarr.child.run_child` end the process themselves.
        Idempotent."""
        if self._stopped.is_set():
            return
        if self._loop is None:
            if self._owns_router:
                self.router.close()
            self._stopped.set()
            return
        try:
            asyncio.run_coroutine_threadsafe(self._stop(grace), self._loop).result()
        finally:
            self._shutdown_loop()
            if self._owns_router:
                self.router.close()
            self._stopped.set()

    def _at_rest(self, timeout: float) -> bool:
        """Whether no handler is at work any more within ``timeout`` seconds."""
        return self._dispatcher is None or self._dispatcher.at_rest(timeout)

    @contextlib.contextmanager
    def _ending_in_time(
        self, grace: float, until: Callable[[], None] | None = None
    ) -> Iterator[Callable[[], None]]:
        """What :meth:`run` and :func:`~angzarr.child.run_child` start, serve and
        stop a host in. It gives the function that waits until the process is told
        to stop: by SIGTERM, by SIGINT, or since ``until``, called on a thread of
        its own, returned. From then on the stop within ``grace`` and the writing
        of what is logged and printed have that time and a second; then the process
        ends with status 0, whatever holds its threads. It ends so too at the end
        of this, when a handler outlived the grace: Python's own exit would wait
        for the handler's thread."""
        told, left = threading.Event(), threading.Event()

        def end_in_time() -> None:
            stops = signals.heard()
            told.set()
            if not stops:
                return
            ends = time.monotonic() + (grace or 0) + _WRITE_OUT
            in_time = left.wait(ends - time.monotonic())
            # Left by an exception, a second interrupt say, with a handler at work.
            if not in_time or not self._at_rest(max(0.0, ends - time.monotonic())):
                self._remove_socket()
                os._exit(0)

        def tell_after() -> None:
            until()
            signals.tell()

        def wait_until_told() -> None:
            told.wait()
            signals.restore()

        with StopSignals() as signals:
            _thread("angzarr-end", end_in_time)
            if until is not None:
                _thread("angzarr-until", tell_after)
            try:
                yield wait_until_told
                _write_out(*([logging.shutdown] if self._outlived else []))
                if self._outlived:
                    os._exit(0)
            finally:
                left.set()

    def wait(self, timeout: float | None = None) -> bool:
        """Block until the host stops; True once it has."""
        return self._stopped.wait(timeout)

    def run(self, address: str | None = None, grace: float = 5.0) -> None:
        """Start, serve until SIGTERM or SIGINT, then stop. The handlers are
        installed before the server starts, so a signal during startup stops
        the host gracefully; the previous handlers are restored on return. It
        does not return, but ends the process with status 0, when a handler
        outlives ``grace``, or when the stop and the writing of what is logged and
        printed take more than a second beyond it: nothing after this call is run
        then, ``atexit`` functions included."""
        with self._ending_in_time(grace) as wait_until_told:
            try:
                self.start(address)
                _log.info(
                    "server_started",
                    extra={
                        log_fields.SERVICES: self.services,
                        log_fields.LISTEN: self.address,
                    },
                )
                wait_until_told()
            finally:
                self.stop(grace)
                if self.address:
                    _log.info(
                        "server_shutdown", extra={log_fields.SERVICES: self.services}
                    )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    # --- health --------------------------------------------------------

    def health_status(self, service: str = "") -> int | None:
        """The health status currently published for ``service`` (``""`` is
        the overall server); None before the host has started."""
        history = self.health_history(service)
        return history[-1] if history else None

    def health_history(self, service: str = "") -> list[int]:
        """Every health status published for ``service``, in order."""
        if self._health is None:
            return []
        return list(self._health.history.get(service, []))

    def _following_readiness(self) -> list[str]:
        """The names whose status is readiness: its own, the overall server's
        (liveness is SERVING while the server serves) and each service's."""
        return [READINESS_SERVICE, "", *self.services]

    # --- event-loop side -----------------------------------------------

    async def _start(self, address: str) -> str:
        executor = ThreadPoolExecutor(
            max_workers=self._max_workers, thread_name_prefix="angzarr-dispatch"
        )
        dispatcher = _Dispatcher(executor)
        self._dispatcher = dispatcher
        server = grpc.aio.server(options=_SERVER_OPTIONS)
        router = self.router
        if COMPONENT_SERVICE in self.services:
            component_pb2_grpc.add_ComponentServiceServicer_to_server(
                _ComponentServicer(self.descriptor), server
            )
        if self._kind == COMMAND_HANDLER_SERVICE:
            command_handler_pb2_grpc.add_CommandHandlerServiceServicer_to_server(
                _CommandHandlerServicer(router, dispatcher),
                server,
            )
        if self._kind == POLICY_SERVICE:
            policy_pb2_grpc.add_PolicyServiceServicer_to_server(
                _PolicyServicer(router, dispatcher), server
            )
        if self._kind == PROJECTOR_SERVICE:
            projector_pb2_grpc.add_ProjectorServiceServicer_to_server(
                _ProjectorServicer(router, dispatcher), server
            )
        if self._kind == REACTOR_SERVICE:
            reactor_pb2_grpc.add_ReactorServiceServicer_to_server(
                _ReactorServicer(router, dispatcher), server
            )
        if self._upcaster is not None:
            upcaster_pb2_grpc.add_UpcasterServiceServicer_to_server(
                _UpcasterServicer(self._upcaster, dispatcher), server
            )
        for service in self._app_services:
            service.add_to_server(service.servicer, server)

        health = _RecordingHealth()
        health_pb2_grpc.add_HealthServicer_to_server(health, server)
        await health.set(LIVENESS_SERVICE, _SERVING)
        for name in self._following_readiness():
            await health.set(name, _NOT_SERVING)
        self._health = health

        port = server.add_insecure_port(address)
        if address.startswith("unix:"):
            self._socket_path = address[len("unix:") :].removeprefix("//")
            bound = address
        else:
            bound = f"{address.rpartition(':')[0]}:{port}"
        await server.start()
        self._server = server

        signal_bound = TransportSignal()
        signal_bound.mark_bound()
        probes: list[Probe] = [TransportProbe(signal_bound)]
        interval, timeout = readiness.probe_config_from_env()
        self._supervisor = asyncio.create_task(
            readiness.run_supervisor(
                probes=probes,
                health_servicer=health,
                service_names=self._following_readiness(),
                interval=interval,
                timeout=timeout,
            )
        )
        return bound

    async def _stop(self, grace: float | None) -> None:
        ends = time.monotonic() + (grace or 0)
        if self._supervisor is not None:
            self._supervisor.cancel()
            try:
                await self._supervisor
            except asyncio.CancelledError:
                pass
        if self._health is not None:
            for name in self._following_readiness():
                await self._health.set(name, _NOT_SERVING)
        if self._server is not None:
            await self._server.stop(grace)
        if self._health is not None:
            await self._health.set(LIVENESS_SERVICE, _NOT_SERVING)
        if self._dispatcher is not None:
            # A handler whose caller gave its call up is still at work. The
            # loop may wait for it: it serves nothing any more.
            left = max(0.0, ends - time.monotonic())
            self._outlived = not self._dispatcher.end(left)
        self._remove_socket()

    def _remove_socket(self) -> None:
        if self._socket_path:
            with contextlib.suppress(FileNotFoundError):
                os.remove(self._socket_path)

    def _shutdown_loop(self) -> None:
        loop, thread = self._loop, self._thread
        if loop is None:
            return
        loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=30)
        loop.close()
        self._loop = None
        self._thread = None
