"""The names of the fields in what the library logs, all of them: a leaf that the
router and the host both use. They are those of angzarr-project's
``docs/design/logging.md`` section 2, the same in every language, and in traces
and measures. Each has a dot, so none is a name that a log record has itself."""

from __future__ import annotations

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
