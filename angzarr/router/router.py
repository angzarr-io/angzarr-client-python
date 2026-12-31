"""The router: one business process hosts one component (decision 14.19),
and the router hands each delivery to it, on the component contract's
messages (``io.angzarr.component.v1``, decision 14.118):

- ``Handle`` (a command) and ``Record`` (a fact; decision 14.121) to the
  aggregate;
- ``React`` (one event of a delivery) and ``HandleRefusal`` (one refusal of a
  command it sent) to the policy;
- ``Project`` (one event of a delivery) to the projector;
- ``Verdict``, ``React`` and ``HandleRefusal`` (one event, or one refusal) to
  the reactor.

A call is what its stream's parts make (:mod:`.calls`).

A delivery for a kind it does not host is ``ANGZARR_REASON_NO_COMPONENT_OF_KIND``;
a router hosting nothing ``ANGZARR_REASON_NO_HANDLERS_REGISTERED``; a second
component ``ANGZARR_REASON_DUPLICATE_COMPONENT``, naming the one registered and
the one refused."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from ..proto.io.angzarr.component.v1 import reactor_pb2
from ..proto.io.angzarr.v1 import reason_args, types_pb2
from .calls import EventCall, HandleCall, RecordCall
from .errors import (
    DUPLICATE_COMPONENT,
    NO_COMPONENT_OF_KIND,
    NO_HANDLERS_REGISTERED,
    CodedError,
)

if TYPE_CHECKING:
    from typing import Self

_AGGREGATE = types_pb2.COMPONENT_KIND_AGGREGATE
_POLICY = types_pb2.COMPONENT_KIND_POLICY
_PROJECTOR = types_pb2.COMPONENT_KIND_PROJECTOR
_REACTOR = types_pb2.COMPONENT_KIND_REACTOR


class Router:
    """Hosts one component's dispatch table: an aggregate, a policy, a
    projector or a reactor. Registration is not safe for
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
    register_policy = _register
    register_projector = _register

    def register_reactor(self, dispatch) -> None:
        """Host a reactor's table, one whose acts and verdicts fit
        (:meth:`~.reactor.ReactorDispatch.check`)."""
        dispatch.check()
        self._register(dispatch)

    def _hosted(self, kind: int):
        component = self._component
        if component is None:
            raise CodedError(NO_HANDLERS_REGISTERED)
        if component.kind != kind:
            raise CodedError(NO_COMPONENT_OF_KIND)
        return component

    def dispatch_handle(self, call: HandleCall):
        """``CommandHandlerService.Handle``: a command for the aggregate."""
        return self._hosted(_AGGREGATE).handle(call)

    def dispatch_record(self, call: RecordCall):
        """``CommandHandlerService.Record``: a fact for the aggregate."""
        return self._hosted(_AGGREGATE).record(call)

    def dispatch_react(self, call: EventCall):
        """``PolicyService.React``: one event for the policy."""
        return self._hosted(_POLICY).react(call)

    def dispatch_handle_refusal(self, refused: types_pb2.RefusedCommand):
        """``PolicyService.HandleRefusal``: a RefusedCommand for the policy."""
        return self._hosted(_POLICY).handle_refusal(refused)

    def dispatch_project(self, call: EventCall):
        """``ProjectorService.Project``: one event for the projector."""
        return self._hosted(_PROJECTOR).project(call)

    def dispatch_reactor_verdict(self, request: reactor_pb2.VerdictRequest):
        """``ReactorService.Verdict``: whether the reactor is to act."""
        return self._hosted(_REACTOR).verdict(request)

    def dispatch_reactor_react(self, trigger: reactor_pb2.ReactorTrigger):
        """``ReactorService.React``: one event for the reactor to act on."""
        return self._hosted(_REACTOR).react(trigger)

    def dispatch_reactor_handle_refusal(self, refusal: reactor_pb2.ReactorRefusal):
        """``ReactorService.HandleRefusal``: one refusal for the reactor to act
        on."""
        return self._hosted(_REACTOR).handle_refusal(refusal)
