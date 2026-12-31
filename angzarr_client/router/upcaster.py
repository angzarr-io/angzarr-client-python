"""An upcaster's rules, :class:`UpcasterDispatch`: the client library's side
of the upcaster sidecar's ``UpcasterService.Upcast`` (decisions 14.39, 14.96
and 14.97; angzarr-project ``docs/design/upcasting.md`` §6), a port of
angzarr-router's ``UpcasterDispatch``. An upcaster is part of the component
whose streams it upcasts, never a component of its own, and a host serving
it serves nothing else (``ANGZARR_REASON_UPCASTER_WITH_COMPONENT`` is the
host's). It describes its rules (:meth:`UpcasterDispatch.descriptor`,
decision 14.155): what the sidecar answers ``ComponentService.Describe``
with, the upcaster arm naming its component and aggregate, and each rule
the type it takes and the types it produces. The coordinator checks that
description against its component's current types and sends the sidecar
only the payloads a rule takes.

A rule brings one payload type to a newer shape, one of the types it
declares it produces. Each payload is brought through every rule its type
reaches, in turn, each rule at most once (a v1 to v2 rule, then v2 to v3; a
rule re-encoding its own type runs once), and is answered as is when no
rule applies. A split rule (:meth:`UpcasterDispatch.split_rule`) answers
several payloads for one stored event (decision 14.123, upcasting.md §7):
each part is brought on through the rules its own type reaches, and the
parts are answered (n, 0), (n, 1), ..., consecutive and in order, part
(n, 0) carrying the count. A split into one part is no split (the plain
key). The answer is keyed, never positional: a stream page by its sequence
(with its part), a lone command or fact payload by ``NoSequence`` (decision
14.97), which cannot split. A page's sequence and EventMeta are the
coordinator's and stay as stored, so a rule sees and answers the payload
alone: an ``Any``, or a message, which is packed as the router packs every
payload. A rule that fails, a split into no parts and a split of a lone
payload are rule bugs (decision 14.37), with no key of their own: the cause
is the rule's source type.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from google.protobuf import any_pb2

from ..proto.io.angzarr.component.v1 import upcaster_pb2 as cpb
from ..proto.io.angzarr.v1 import types_pb2
from .context import as_any, page_event
from .errors import CodedError, bug, escaped, type_name

# One rule: an old payload to a newer shape (another type, or the same type
# re-encoded), an Any or a message.
RuleFn = Callable[[any_pb2.Any], object]

# One split rule: an old payload to its parts, in order, each in a newer
# shape.
SplitFn = Callable[[any_pb2.Any], Iterable[object]]

# The arg of a split rule's bug naming how many parts it answered.
_PARTS = "parts"


def _split_bug(source: str, parts: int) -> CodedError:
    """A split rule's bug: its cause the rule's source type, with the parts
    it answered (upcasting.md §5: a rule bug has no key of its own)."""
    return bug(source, {_PARTS: str(parts)})


@dataclass(frozen=True)
class _Rule:
    """A registered rule, the types it declares it produces, and whether it
    splits."""

    to_types: tuple[str, ...]
    thunk: Callable
    splits: bool

    def run(self, source: str, payload: any_pb2.Any) -> list[any_pb2.Any]:
        """The rule run on ``payload``: its parts, a one-for-one rule's
        always one. What escapes it is answered coded; a split into no parts
        is a rule bug whose cause is ``source``."""
        try:
            answer = self.thunk(payload)
            parts = [as_any(p) for p in answer] if self.splits else [as_any(answer)]
        except Exception as exc:  # noqa: BLE001 - a rule's failure is its bug, coded
            raise escaped(exc) from None
        if not parts:
            raise _split_bug(source, 0)
        return parts


def _keyed(sequence: types_pb2.Sequence, payload: any_pb2.Any | None) -> cpb.Upcasted:
    """An answer keyed by ``sequence``, with ``payload`` when there is one."""
    answer = cpb.Upcasted(sequence=sequence)
    if payload is not None:
        answer.payload.CopyFrom(payload)
    return answer


def _part(at: int, sub: int, count: int, payload: any_pb2.Any) -> cpb.Upcasted:
    """Part ``sub`` of the split of the page at plain sequence ``at``: part 0
    alone carries the ``count``."""
    sequence = types_pb2.Sequence(sequence=at, sub=sub)
    if sub == 0:
        sequence.sub_count = count
    return _keyed(sequence, payload)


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

    def rule(
        self, full_name: str, to_types: Sequence[str], thunk: RuleFn
    ) -> UpcasterDispatch:
        """Register the rule for payloads of the fully-qualified type
        ``full_name``, answering a payload of one of ``to_types`` (fully
        qualified): what its description declares it produces."""
        self._rules[full_name] = _Rule(tuple(to_types), thunk, splits=False)
        return self

    def split_rule(
        self, full_name: str, to_types: Sequence[str], thunk: SplitFn
    ) -> UpcasterDispatch:
        """Register the split rule for stored events of the fully-qualified
        type ``full_name``: one event to its parts, in order (decision
        14.123), each of one of ``to_types`` (fully qualified). It answers
        at least one part."""
        self._rules[full_name] = _Rule(tuple(to_types), thunk, splits=True)
        return self

    def descriptor(
        self, component: str, program_version: str
    ) -> types_pb2.ComponentDescriptor:
        """Its description (decision 14.155), as the sidecar answers
        ``ComponentService.Describe``: the upcaster arm of ``component``,
        the business process it is part of, under ``program_version``, its
        aggregate and each rule's type and produced types, by type."""
        rules = [
            types_pb2.UpcastRule(from_type=from_type, to_types=rule.to_types)
            for from_type, rule in sorted(self._rules.items())
        ]
        return types_pb2.ComponentDescriptor(
            name=component,
            rules_version=program_version,
            upcaster=types_pb2.UpcasterDescriptor(
                aggregate=self._aggregate, rules=rules
            ),
        )

    def upcast(self, payload: any_pb2.Any) -> any_pb2.Any:
        """``payload`` brought through every rule its type reaches, in turn,
        each rule at most once: as is when none applies. A lone payload
        cannot split: a split into more than one part is a rule bug."""
        parts = self.upcast_parts(payload)
        if len(parts) != 1:
            raise _split_bug(type_name(payload.type_url), len(parts))
        return parts[0]

    def upcast_parts(self, payload: any_pb2.Any) -> list[any_pb2.Any]:
        """``payload``'s parts in their current shape, in order: one unless a
        split rule applies. Each part goes on through the rules its own type
        reaches, each rule at most once along its path."""
        return self._bring_on(payload, frozenset())

    def _bring_on(
        self, current: any_pb2.Any, applied: frozenset[str]
    ) -> list[any_pb2.Any]:
        """``current`` through the rules not yet ``applied`` on its path."""
        source = type_name(current.type_url)
        rule = self._rules.get(source)
        if rule is None or source in applied:
            return [current]
        out: list[any_pb2.Any] = []
        for part in rule.run(source, current):
            out.extend(self._bring_on(part, applied | {source}))
        return out

    def _page_answer(self, page: types_pb2.EventPage) -> list[cpb.Upcasted]:
        """One stream page answered: its parts keyed (n, 0..k), part (n, 0)
        carrying the count, or the page's own key when it does not split. A
        page whose body is no aggregate event (a framework meta-event, never
        upcast) is answered keyed by its sequence with no payload."""
        at = types_pb2.Sequence()
        if page.HasField("sequence"):
            at.CopyFrom(page.sequence)
        event = page_event(page)
        if event is None:
            return [_keyed(at, None)]
        parts = self.upcast_parts(event)
        if len(parts) == 1:
            return [_keyed(at, parts[0])]
        return [
            _part(at.sequence, sub, len(parts), payload)
            for sub, payload in enumerate(parts)
        ]

    def dispatch(self, request: cpb.UpcastRequest) -> cpb.UpcastResponse:
        """``UpcasterService.Upcast``: each requested payload in its current
        shape, keyed by its page's sequence (with its part when split), in
        the request's order, or by ``NoSequence`` for a lone payload
        (decisions 14.96, 14.97 and 14.123). Every requested sequence has
        its entry. A request with no input answers none. The first failing
        rule fails the request."""
        arm = request.WhichOneof("input")
        if arm == "lone_payload":
            answered = [
                cpb.Upcasted(
                    no_sequence=cpb.NoSequence(),
                    payload=self.upcast(request.lone_payload),
                )
            ]
        elif arm == "pages":
            answered = [
                answer
                for page in request.pages.events
                for answer in self._page_answer(page)
            ]
        else:
            answered = []
        return cpb.UpcastResponse(pages=answered)
