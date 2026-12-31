"""``describe``: a component's ``ComponentDescriptor``, built from its
dispatch table.

The code generator writes every component's descriptor at build time. That
is replaceable by hand: ``describe(dispatch, ...)`` builds the descriptor
from the dispatch table a hand-written component registers::

    from angzarr import ComponentHost, describe

    table = ProjectorDispatch("Totals", TotalsView).for_aggregates("alpha", "beta")
    host = ComponentHost(program_version=__version__)
    host.add_projector(table, describe(table, program_version=__version__))

The descriptor (``types.proto``, ``ComponentDescriptor``; angzarr-project
docs/design/component-descriptors.md) is its ``name``, its
``program_version`` (the binary's build version, the one every answer reports)
and one arm of its ``kind`` oneof:

- ``aggregate``: its ``aggregate``, its ``state`` (the state message's full
  name; unset for one that declares none), its ``commands`` and ``facts`` (each
  with what its message declares: a command's conflict mode and Refuses, and
  the Emits of both), and EVERY one of its events, each once: those its commands
  and facts emit, each with the events it commutes with;
- ``policy``: its ``input_aggregates``, its ``sends``, and among those the
  facts any aggregate may take (``shared_facts``);
- ``projector``: its ``input_aggregates``, each named (no wildcard
  aggregate, decision 14.53);
- ``reactor``: as a policy's, and whether it is declared ``idempotent``.

What a message declares is named by the fields of messages nested in it
(``Emits``, ``Refuses``, ``CommutesWith``; docs/design/component-options.md),
read from its descriptor, found by full name in the default descriptor pool
(its generated module must be imported); a type not found there is described by
name alone. A fact that any aggregate may take has no Emits of its own: the
aggregate's own declaration says what it records for it, so give that as
``declared_by``. The coordinator checks the descriptor (decision 14.42);
describe does not.
"""

from __future__ import annotations

from collections.abc import Iterable

from google.protobuf.message import Message

from ._ids import message_named
from .proto.io.angzarr.v1 import options_pb2, types_pb2

_AGGREGATE = types_pb2.COMPONENT_KIND_AGGREGATE
_POLICY = types_pb2.COMPONENT_KIND_POLICY
_PROJECTOR = types_pb2.COMPONENT_KIND_PROJECTOR
_REACTOR = types_pb2.COMPONENT_KIND_REACTOR
_KINDS = (_AGGREGATE, _POLICY, _PROJECTOR, _REACTOR)


def _full_name(message) -> str:
    """A message class's (or a type name's, or a type URL's) full name."""
    if isinstance(message, str):
        return message.rpartition("/")[2]
    return message.DESCRIPTOR.full_name


def _named(message, word: str) -> list[str]:
    """The types that ``message``'s nested message ``word`` names by its
    fields, in order; none when it nests no such message."""
    nested = message.nested_types_by_name.get(word) if message is not None else None
    if nested is None:
        return []
    return [f.message_type.full_name for f in nested.fields if f.message_type]


def _command(full_name: str) -> types_pb2.CommandDescriptor:
    message = message_named(full_name)
    described = types_pb2.CommandDescriptor(
        type_name=full_name,
        refuses=_named(message, "Refuses"),
        emits=_named(message, "Emits"),
    )
    if message is not None:
        described.conflict = (
            message.GetOptions().Extensions[options_pb2.command].conflict
        )
    return described


def _fact(full_name: str, declaration) -> types_pb2.FactDescriptor:
    message = message_named(full_name)
    if declaration is not None and _shared(message):
        message = declaration.nested_types_by_name.get(message.name)
    return types_pb2.FactDescriptor(type_name=full_name, emits=_named(message, "Emits"))


def _shared(message) -> bool:
    """Whether ``message`` is a fact that any aggregate may take: one with no
    Emits of its own."""
    return (
        message is not None
        and message.GetOptions().HasExtension(options_pb2.fact)
        and "Emits" not in message.nested_types_by_name
    )


def _events(names: Iterable[str]) -> list[types_pb2.EventDescriptor]:
    """Each of ``names`` once, in order, with the events it commutes with: a
    pair stands on both, though one of them declares it."""
    events = list(dict.fromkeys(names))
    declared = {name: _named(message_named(name), "CommutesWith") for name in events}
    return [
        types_pb2.EventDescriptor(
            type_name=name,
            commutes_with=[
                *declared[name],
                *(
                    other
                    for other in events
                    if name in declared[other] and other not in declared[name]
                ),
            ],
        )
        for name in events
    ]


def _aggregate(dispatch, state_type, declared_by) -> types_pb2.AggregateDescriptor:
    declaration = declared_by.DESCRIPTOR if declared_by is not None else None
    commands = [_command(name) for name in sorted(dispatch.commands)]
    facts = [_fact(name, declaration) for name in sorted(dispatch.facts)]
    emitted = [event for one in (*commands, *facts) for event in one.emits]
    described = types_pb2.AggregateDescriptor(
        aggregate=dispatch.aggregate,
        commands=commands,
        events=_events(emitted),
        facts=facts,
    )
    state = state_type if state_type is not None else dispatch.rebuilder.factory()
    if state_type is not None or isinstance(state, Message):
        described.state.type_name = _full_name(state)
    return described


def _policy(dispatch) -> types_pb2.PolicyDescriptor:
    shared = [name for name in dispatch.sends if _shared(message_named(name))]
    return types_pb2.PolicyDescriptor(
        input_aggregates=dispatch.input_aggregates,
        sends=dispatch.sends,
        shared_facts=shared,
    )


def _reactor(dispatch) -> types_pb2.ReactorDescriptor:
    sent = _policy(dispatch)
    return types_pb2.ReactorDescriptor(
        input_aggregates=sent.input_aggregates,
        sends=sent.sends,
        shared_facts=sent.shared_facts,
        idempotent=dispatch.idempotent,
    )


def describe(
    dispatch,
    *,
    program_version: str | None = None,
    state_type=None,
    declared_by=None,
) -> types_pb2.ComponentDescriptor:
    """The ``ComponentDescriptor`` of ``dispatch``'s component (the module
    docstring says field by field).

    - ``program_version``: the build version; defaults to the table's own.
    - ``state_type`` (an aggregate): the state message class, or its full
      name; defaults to the class the table's rebuilder makes, if any.
    - ``declared_by`` (an aggregate): the message class that declares it in
      its proto, which says what it records for a fact that any aggregate may
      take.

    A table of no component kind raises ``TypeError``.
    """
    kind = getattr(dispatch, "kind", None)
    if kind not in _KINDS:
        raise TypeError(f"not a component's dispatch table: {dispatch!r}")
    descriptor = types_pb2.ComponentDescriptor(
        name=dispatch.name,
        program_version=(
            dispatch.program_version if program_version is None else program_version
        ),
    )
    if kind == _AGGREGATE:
        descriptor.aggregate.CopyFrom(_aggregate(dispatch, state_type, declared_by))
    elif kind == _POLICY:
        descriptor.policy.CopyFrom(_policy(dispatch))
    elif kind == _REACTOR:
        descriptor.reactor.CopyFrom(_reactor(dispatch))
    else:
        descriptor.projector.input_aggregates.extend(dispatch.aggregates)
        descriptor.projector.SetInParent()
    return descriptor
