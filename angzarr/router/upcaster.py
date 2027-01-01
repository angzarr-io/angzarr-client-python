"""An upcaster's rules, :class:`UpcasterDispatch`: the client library's side
of the upcaster sidecar's ``UpcasterService.Upcast`` (angzarr-project
``docs/design/upcasting.md``). An upcaster is part of the component whose
streams it upcasts, never a component of its own, and a host serving it serves
nothing else (``ANGZARR_REASON_UPCASTER_WITH_COMPONENT`` is the host's). It
describes its rules (:meth:`UpcasterDispatch.descriptor`, decision 14.155):
the type each takes and the one it produces. The coordinator checks that
description against its component's current types and sends the sidecar only
the payloads a rule takes.

A rule brings one payload type to one newer shape, one for one. Each payload is
brought through every rule its type reaches, in turn, each rule at most once
(a v1 to v2 rule, then v2 to v3; a rule re-encoding its own type runs once),
and is answered as is when no rule applies. The answer is keyed: an event by
its sequence, a lone command or fact payload by ``NoSequence``. An event's
sequence and EventMeta are the coordinator's and stay as stored, so a rule sees
and answers the payload alone: an ``Any``, or a message, which is packed as the
router packs every payload. A rule that fails is a rule's bug (decision 14.37).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from google.protobuf import any_pb2

from ..proto.io.angzarr.component.v1 import upcaster_pb2 as cpb
from ..proto.io.angzarr.v1 import types_pb2
from .context import as_any, plain, readable, sequence_at, stream_event
from .errors import escaped, type_name
from .plain import answer_of, plain_function

# One rule: an old payload to a newer shape (another type, or the same type
# re-encoded), an Any or a message.
RuleFn = Callable[[any_pb2.Any], object]


@dataclass(frozen=True)
class _Rule:
    """A registered rule, and the type it declares it produces."""

    to_type: str
    thunk: RuleFn

    def run(self, payload: any_pb2.Any) -> any_pb2.Any:
        """The rule run on ``payload``. What escapes it is answered coded."""
        try:
            return as_any(answer_of(self.thunk, payload))
        except Exception as exc:  # noqa: BLE001 - a rule's failure is its bug, coded
            raise escaped(exc) from None


class UpcasterDispatch:
    """The rules of one aggregate's upcaster: ``name``, the upcaster's own,
    and ``aggregate``, whose streams, commands and facts it upcasts."""

    kind = types_pb2.COMPONENT_KIND_UPCASTER

    def __init__(self, name: str, aggregate: str) -> None:
        self._name = name
        self._aggregate = aggregate
        self._rules: dict[str, _Rule] = {}

    @property
    def name(self) -> str:
        """The upcaster's name."""
        return self._name

    @property
    def aggregate(self) -> str:
        """The aggregate it upcasts."""
        return self._aggregate

    def rule(self, full_name: str, to_type: str, thunk: RuleFn) -> UpcasterDispatch:
        """Register the rule for payloads of the fully-qualified type
        ``full_name``, answering a payload of ``to_type`` (fully qualified):
        what its description declares it produces."""
        self._rules[full_name] = _Rule(to_type, plain_function(thunk))
        return self

    def descriptor(
        self, component: str, program_version: str
    ) -> types_pb2.ComponentDescriptor:
        """Its description (decision 14.155), as the sidecar answers
        ``ComponentService.Describe``: the upcaster arm of ``component``, the
        business process it is part of, under ``program_version``, and each
        rule's type and the one it produces, by type."""
        rules = [
            types_pb2.UpcastRule(from_type=from_type, to_type=rule.to_type)
            for from_type, rule in sorted(self._rules.items())
        ]
        return types_pb2.ComponentDescriptor(
            name=component,
            program_version=program_version,
            upcaster=types_pb2.UpcasterDescriptor(component=component, rules=rules),
        )

    def upcast(self, payload: any_pb2.Any) -> any_pb2.Any:
        """``payload`` brought through every rule its type reaches, in turn,
        each rule at most once: as is when none applies."""
        applied: set[str] = set()
        current = payload
        while True:
            source = type_name(current.type_url)
            rule = self._rules.get(source)
            if rule is None or source in applied:
                return current
            applied.add(source)
            current = rule.run(current)

    def answer(self, request: cpb.UpcastRequest) -> cpb.UpcastResponse:
        """The payloads of one message of ``UpcasterService.Upcast``, the events of
        a book or a lone one, in their current shape. A failing rule raises, and
        ends the stream. An event that is none of the aggregate's (a framework
        meta-event) is never upcast, and is left out."""
        if request.WhichOneof("input") == "lone_payload":
            readable(request.serialization, request.lone_payload.type_url)
            lone = cpb.UpcastPayload(
                no_sequence=cpb.NoSequence(), payload=self.upcast(request.lone_payload)
            )
            return cpb.UpcastResponse(payloads=[lone])
        upcast = (self._of_event(page) for page in request.events.pages)
        return cpb.UpcastResponse(payloads=[one for one in upcast if one is not None])

    def _of_event(self, page: types_pb2.EventPage) -> cpb.UpcastPayload | None:
        event = stream_event(page)
        if event is None:
            return None
        readable(page.serialization, event.type_url)
        return cpb.UpcastPayload(
            sequence=sequence_at(plain(page.sequence)), payload=self.upcast(event)
        )
