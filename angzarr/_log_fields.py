"""The names of the fields in what the library logs, all of them: a leaf that the
router and the host both use. They are those of angzarr-project's
``docs/design/logging.md`` section 2, the same in every language, and in traces
and measures. Each has a dot, so none is a name that a log record has itself."""

from __future__ import annotations

import uuid

#: The aggregate of a stream, its root as text, and the sequence of an event in it.
AGGREGATE = "angzarr.aggregate"
ROOT = "angzarr.root"
SEQUENCE = "angzarr.event.sequence"
#: What :func:`place` answers, at most.
PLACE = (AGGREGATE, ROOT, SEQUENCE)

#: The full type name of a command, a fact or an event.
MESSAGE_TYPE = "angzarr.message.type"
#: The key of a failure.
ERROR_TYPE = "error.type"
#: A failure's own text, its key and its args, where no exception goes with the line.
EXCEPTION_MESSAGE = "exception.message"
#: The gRPC status that a refused value stands for, by name.
STATUS_CODE = "rpc.status_code"
#: Where a host serves, as gRPC writes it: ``host:port`` or ``unix:path``.
LISTEN = "angzarr.listen"
#: The gRPC services that a host serves.
SERVICES = "angzarr.services"
#: A readiness probe.
PROBE = "angzarr.probe"
#: What a validated value is called.
FIELD = "angzarr.field"
#: What it was to be.
PREDICATE = "angzarr.predicate"


def place(cover, sequence: int | None = None) -> dict[str, object]:
    """The fields of the stream that ``cover`` names, and of the event at
    ``sequence`` in it. What is not known is left out."""
    root = b"" if cover is None else cover.root.value
    fields = {
        AGGREGATE: "" if cover is None else cover.aggregate,
        ROOT: str(uuid.UUID(bytes=root)) if len(root) == 16 else root.hex(),
    }
    known: dict[str, object] = {name: value for name, value in fields.items() if value}
    return known if sequence is None else {**known, SEQUENCE: sequence}
