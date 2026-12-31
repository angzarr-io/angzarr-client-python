"""The names of the fields in what the library logs, all of them: a leaf that the
router and the host both use. The same thing has the same name in angzarr's
traces and measures, and OpenTelemetry's where it has one. Each has a dot, so
none is a name that a log record has itself."""

from __future__ import annotations

#: The full type name of a command, a fact or an event.
MESSAGE_TYPE = "angzarr.message.type"
#: The key of a failure.
ERROR_TYPE = "error.type"
#: A failure whole, its key and its args.
ERROR_MESSAGE = "error.message"
#: The gRPC status that a refused value stands for, by name.
STATUS_CODE = "rpc.response.status_code"
#: Where a host serves, as gRPC writes it: ``host:port`` or ``unix:path``.
ADDRESS = "angzarr.host.address"
#: The gRPC services that a host serves.
SERVICES = "angzarr.host.services"
#: A readiness probe.
PROBE = "angzarr.probe.name"
#: What a validated value is called.
FIELD = "angzarr.validation.field"
#: What it was to be.
PREDICATE = "angzarr.validation.predicate"
