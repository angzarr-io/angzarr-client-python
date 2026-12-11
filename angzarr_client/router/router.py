"""The router: one business process hosts one component (decision 14.19),
and the router hands each delivery to it, on the component contract's
messages (``io.angzarr.component.v1``, decision 14.118):

- ``Handle`` (a command) and ``Record`` (a fact; decision 14.121) to the
  aggregate;
- ``React`` (one stream's book of events) and ``ReactToRefusal`` (one
  refusal of a command it sent) to the policy or the process manager;
- ``Project`` (one stream's run) to the projector.

A delivery for a kind it does not host is ``ANGZARR_REASON_NO_COMPONENT_OF_KIND``;
a router hosting nothing ``ANGZARR_REASON_NO_HANDLERS_REGISTERED``; a second
component ``ANGZARR_REASON_DUPLICATE_COMPONENT``, naming the one registered and
the one refused."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from ..proto.io.angzarr.v1 import reason_args, types_pb2
from .errors import (
    DUPLICATE_COMPONENT,
    NO_COMPONENT_OF_KIND,
    NO_HANDLERS_REGISTERED,
    CodedError,
)

if TYPE_CHECKING:
    from typing_extensions import Self

_AGGREGATE = types_pb2.COMPONENT_KIND_AGGREGATE
_PROCESS_MANAGER = types_pb2.COMPONENT_KIND_PROCESS_MANAGER
_POLICY = types_pb2.COMPONENT_KIND_POLICY
_PROJECTOR = types_pb2.COMPONENT_KIND_PROJECTOR


class Router:
    """Hosts one component's dispatch table: an aggregate, a process
    manager, a policy or a projector. Registration is not safe for
    concurrent use; dispatch is (it keeps no state between deliveries)."""

    def __init__(self) -> None:
        self._component = None
        self._lock = threading.Lock()

    def close(self) -> None:
        """Drop the hosted component: a closed router hosts nothing."""
        self._component = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    @property
    def component(self):
        """The hosted dispatch table, None when it hosts none."""
        return self._component

    def refuse_another(self, refused: str) -> CodedError:
        """``ANGZARR_REASON_DUPLICATE_COMPONENT``: the component registered
        and the one refused."""
        held = self._component
        return CodedError(
            DUPLICATE_COMPONENT,
            extras={
                reason_args.REGISTERED: held.name if held is not None else "",
                reason_args.REFUSED: refused,
            },
        )

    def _register(self, dispatch) -> None:
        with self._lock:
            if self._component is not None:
                raise self.refuse_another(dispatch.name)
            self._component = dispatch

    register_aggregate = _register
    register_process_manager = _register
    register_policy = _register
    register_projector = _register

    def _hosted(self, kind: int):
        component = self._component
        if component is None:
            raise CodedError(NO_HANDLERS_REGISTERED)
        if component.kind != kind:
            raise CodedError(NO_COMPONENT_OF_KIND)
        return component

    def dispatch_handle(self, request):
        """``CommandHandlerService.Handle``: a command for the aggregate."""
        return self._hosted(_AGGREGATE).handle(request)

    def dispatch_record(self, request):
        """``CommandHandlerService.Record``: a fact for the aggregate."""
        return self._hosted(_AGGREGATE).record(request)

    def dispatch_react(self, request):
        """``PolicyService.React``: one stream's book for the policy."""
        return self._hosted(_POLICY).react(request)

    def dispatch_react_to_refusal(self, request):
        """``PolicyService.ReactToRefusal``: a RefusedCommand for the
        policy."""
        return self._hosted(_POLICY).react_to_refusal(request)

    def dispatch_pm_react(self, request):
        """``ProcessManagerService.React``: one stream's book, with the
        instance's history, for the process manager."""
        return self._hosted(_PROCESS_MANAGER).react(request)

    def dispatch_pm_react_to_refusal(self, request):
        """``ProcessManagerService.ReactToRefusal``: a refusal, with the
        instance's history, for the process manager."""
        return self._hosted(_PROCESS_MANAGER).react_to_refusal(request)

    def dispatch_project(self, request):
        """``ProjectorService.Project``: one stream's run for the
        projector."""
        return self._hosted(_PROJECTOR).project(request)
