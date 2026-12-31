"""``describe``: a component's ``ComponentDescriptor``, built from its
dispatch table.

The code generator writes every component's descriptor at build time. That
is replaceable by hand: ``describe(dispatch, ...)`` builds the descriptor
from the dispatch table a hand-written component registers::

    from angzarr_client import ComponentHost, describe

    table = ProjectorDispatch("Totals", TotalsView).for_aggregates("alpha", "beta")
    host = ComponentHost(program_version=__version__)
    host.add_projector(table, describe(table, program_version=__version__))

The descriptor (``types.proto``, ``ComponentDescriptor``; decision 14.78)
is its ``name``, its program version (``rules_version`` in the message: the
binary's build version, the one every answer reports) and one arm of its ``kind`` oneof:

- ``aggregate``: its ``aggregate``, its ``state`` (the state message's full
  name), its ``commands`` and ``facts`` (each with what its ``(command)`` or
  ``(fact)`` option declares: conflict mode, refusals, emits, and its
  ``(root)`` field), and EVERY one of its events, each once (those it folds
  and those its commands and facts emit), each with its ``commutes_with``;
- ``process_manager``: its ``aggregate``, its ``state``, its
  ``input_aggregates`` and ``sends`` (given to :func:`describe`: a process
  manager's table holds neither), its ``starting_types`` and its own
  ``events`` (those it folds);
- ``policy``: its ``input_aggregates``, its one ``output_aggregate`` and its
  ``sends``;
- ``projector``: its ``input_aggregates``, each named (no wildcard
  aggregate, decision 14.53).

A command's, fact's or event's options are read from its message
descriptor, found by full name in the default descriptor pool (its
generated module must be imported); a type not found there is described by
name alone. The coordinator checks the descriptor (decision 14.42); describe
does not.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from google.protobuf import descriptor_pool
from google.protobuf.descriptor import FieldDescriptor

from .proto.io.angzarr.v1 import options_pb2, types_pb2

_AGGREGATE = types_pb2.COMPONENT_KIND_AGGREGATE
_PROCESS_MANAGER = types_pb2.COMPONENT_KIND_PROCESS_MANAGER
_POLICY = types_pb2.COMPONENT_KIND_POLICY
_PROJECTOR = types_pb2.COMPONENT_KIND_PROJECTOR
_KINDS = (_AGGREGATE, _PROCESS_MANAGER, _POLICY, _PROJECTOR)
_UUID = types_pb2.UUID.DESCRIPTOR.full_name


def _full_name(message) -> str:
    """A message class's (or a type name's, or a type URL's) full name."""
    if isinstance(message, str):
        return message.rpartition("/")[2]
    return message.DESCRIPTOR.full_name


def _message(full_name: str):
    """The message descriptor of ``full_name`` in the default pool, or None
    when its module is not imported."""
    try:
        return descriptor_pool.Default().FindMessageTypeByName(full_name)
    except KeyError:
        return None


def _option(message, extension):
    """``message``'s option ``extension`` when it sets it, else None."""
    if message is None:
        return None
    options = message.GetOptions()
    return options.Extensions[extension] if options.HasExtension(extension) else None


def _root(message) -> types_pb2.RootField | None:
    """The field of ``message`` marked ``(root)``, by number and kind
    (decision 14.150), or None when it marks none."""
    if message is None:
        return None
    for field in message.fields:
        options = field.GetOptions()
        if not (
            options.HasExtension(options_pb2.root)
            and options.Extensions[options_pb2.root]
        ):
            continue
        if field.type == FieldDescriptor.TYPE_STRING:
            kind = types_pb2.ROOT_KIND_NATURAL_KEY
        elif field.message_type is not None and field.message_type.full_name == _UUID:
            kind = types_pb2.ROOT_KIND_UUID
        else:
            kind = types_pb2.ROOT_KIND_UNSPECIFIED
        return types_pb2.RootField(number=field.number, kind=kind)
    return None


def _command(full_name: str) -> types_pb2.CommandDescriptor:
    message = _message(full_name)
    described = types_pb2.CommandDescriptor(type_name=full_name)
    option = _option(message, options_pb2.command)
    if option is not None:
        described.conflict = option.conflict
        described.refuses.extend(option.refuses)
        described.emits.extend(option.emits)
    root = _root(message)
    if root is not None:
        described.root.CopyFrom(root)
    return described


def _fact(full_name: str) -> types_pb2.FactDescriptor:
    message = _message(full_name)
    described = types_pb2.FactDescriptor(type_name=full_name)
    option = _option(message, options_pb2.fact)
    if option is not None:
        described.emits.extend(option.emits)
    root = _root(message)
    if root is not None:
        described.root.CopyFrom(root)
    return described


def _event(full_name: str) -> types_pb2.EventDescriptor:
    message = _message(full_name)
    commutes = (
        message.GetOptions().Extensions[options_pb2.commutes_with] if message else []
    )
    return types_pb2.EventDescriptor(type_name=full_name, commutes_with=list(commutes))


def _unique(names: Iterable[str]) -> list[str]:
    seen: list[str] = []
    for name in names:
        if name not in seen:
            seen.append(name)
    return seen


def _state(dispatch, state_type) -> types_pb2.StateDescriptor:
    state = state_type if state_type is not None else type(dispatch.rebuilder.factory())
    return types_pb2.StateDescriptor(type_name=_full_name(state))


def _process_manager(
    dispatch, state_type, declares: ProcessManagerDeclares
) -> types_pb2.ProcessManagerDescriptor:
    return types_pb2.ProcessManagerDescriptor(
        aggregate=dispatch.aggregate,
        state=_state(dispatch, state_type),
        input_aggregates=list(declares.input_aggregates),
        starting_types=[_full_name(t) for t in declares.starting_types],
        sends=[_full_name(t) for t in declares.sends],
        events=sorted(dispatch.rebuilder.appliers),
    )


def _aggregate(dispatch, state_type) -> types_pb2.AggregateDescriptor:
    commands = [_command(name) for name in sorted(dispatch.commands)]
    facts = [_fact(name) for name in sorted(dispatch.facts)]
    emitted = [e for c in commands for e in c.emits] + [
        e for f in facts for e in f.emits
    ]
    events = _unique([*sorted(dispatch.rebuilder.appliers), *emitted])
    return types_pb2.AggregateDescriptor(
        aggregate=dispatch.aggregate,
        state=_state(dispatch, state_type),
        commands=commands,
        events=[_event(name) for name in events],
        facts=facts,
    )


@dataclass(frozen=True)
class ProcessManagerDeclares:
    """What a process manager's descriptor declares that its dispatch table
    does not hold: ``input_aggregates``, the aggregates whose events it
    reads; ``starting_types``, the event types that may start an instance;
    ``sends``, the commands and facts it sends (decision 14.126). Types are
    message classes or full names (a type URL is cut to its name)."""

    input_aggregates: Iterable[str] = ()
    starting_types: Iterable = ()
    sends: Iterable = ()


def describe(
    dispatch,
    *,
    program_version: str | None = None,
    state_type=None,
    declares: ProcessManagerDeclares | None = None,
) -> types_pb2.ComponentDescriptor:
    """The ``ComponentDescriptor`` of ``dispatch``'s component (the module
    docstring says field by field).

    - ``program_version``: the build version; defaults to the table's own.
    - ``state_type`` (an aggregate or a process manager): the state message
      class, or its full name; defaults to the class the table's rebuilder
      makes.
    - ``declares`` (a process manager): its input aggregates, starting
      types and sends (:class:`ProcessManagerDeclares`); none by default.

    A table of no component kind raises ``TypeError``.
    """
    kind = getattr(dispatch, "kind", None)
    if kind not in _KINDS:
        raise TypeError(f"not a component's dispatch table: {dispatch!r}")
    descriptor = types_pb2.ComponentDescriptor(
        name=dispatch.name,
        rules_version=(
            dispatch.program_version if program_version is None else program_version
        ),
    )
    if kind == _AGGREGATE:
        descriptor.aggregate.CopyFrom(_aggregate(dispatch, state_type))
    elif kind == _PROCESS_MANAGER:
        descriptor.process_manager.CopyFrom(
            _process_manager(dispatch, state_type, declares or ProcessManagerDeclares())
        )
    elif kind == _POLICY:
        descriptor.policy.CopyFrom(
            types_pb2.PolicyDescriptor(
                input_aggregates=dispatch.input_aggregates,
                output_aggregate=dispatch.output_aggregate,
                sends=dispatch.sends,
            )
        )
    else:
        descriptor.projector.CopyFrom(
            types_pb2.ProjectorDescriptor(input_aggregates=dispatch.aggregates)
        )
    return descriptor
