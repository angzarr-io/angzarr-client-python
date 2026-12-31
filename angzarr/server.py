"""Environment-driven settings for component processes: logging and the
transport (TCP address or Unix socket) a component host binds. The host
itself is :class:`angzarr.host.ComponentHost`."""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import UTC, datetime

# What a log record has itself; the rest is what its ``extra`` gave it.
_RECORDS_OWN = {*vars(logging.makeLogRecord({})), "message", "asctime", "taskName"}


def _shown(value):
    """``value`` if JSON takes it, else as Python shows it."""
    try:
        return json.loads(json.dumps(value, default=repr, allow_nan=False))
    except Exception:  # noqa: BLE001 - whatever it is, the line is written
        return repr(value)


class _JsonLines(logging.Formatter):
    """A record as a JSON object: ``timestamp`` in UTC, ``level``, ``logger``,
    ``event``, its key, then each field under its name, and ``exception``. A
    field of one of these names has an underscore after it."""

    def format(self, record: logging.LogRecord) -> str:
        at = datetime.fromtimestamp(record.created, UTC)
        line = {
            "timestamp": at.isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "event": record.getMessage(),
        }
        for name, value in vars(record).items():
            if name not in _RECORDS_OWN:
                clashes = name in line or name == "exception"
                line[f"{name}_" if clashes else name] = _shown(value)
        if record.exc_info and record.exc_info[0]:
            line["exception"] = self.formatException(record.exc_info)
        return json.dumps(line)


def configure_logging() -> None:
    """Write each line that is logged, from info on, to stdout as a JSON object,
    in place of the handlers that the root logger has. For the program to call:
    the library configures nothing itself."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_JsonLines())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)


#: Audit #77: env var name for the full TCP bind address override
#: (``host:port``). When set, supersedes the default
#: ``[::]:{port}`` composition and the ``PORT`` env resolution.
#: IPv6 hosts must include brackets (e.g. ``[::1]:50052``); IPv4
#: hosts are written bare.
ENV_BIND_ADDRESS = "ANGZARR_BIND_ADDRESS"

#: Default TCP bind host. ``"[::]"`` is the IPv6 wildcard, which on
#: Linux (``IPV6_V6ONLY=0`` by default) accepts both IPv4 (via
#: IPv4-mapped IPv6) and IPv6 connections.
DEFAULT_BIND_HOST = "[::]"


def resolve_bind_address(default_port: int = 50052) -> str:
    """Compute the TCP bind address.

    Audit #77: returns ``ANGZARR_BIND_ADDRESS`` verbatim when set,
    otherwise composes ``[::]:{port}`` where ``port`` comes from the
    ``PORT`` env var or ``default_port``.
    """
    override = os.environ.get(ENV_BIND_ADDRESS)
    if override:
        return override
    port = os.environ.get("PORT", str(default_port))
    return f"{DEFAULT_BIND_HOST}:{port}"


def get_transport_config() -> tuple[str, str]:
    """Get transport configuration from environment.

    Returns:
        Tuple of (transport_type, address)
        - For TCP: ("tcp", "[::]:{port}") — overridable via
          ``ANGZARR_BIND_ADDRESS``
        - For UDS: ("uds", "unix://{socket_path}")
    """
    transport = os.environ.get("TRANSPORT_TYPE", "tcp").lower()

    if transport == "uds":
        base_path = os.environ.get("UDS_BASE_PATH", "/tmp/angzarr")
        service_name = os.environ.get("SERVICE_NAME", "business")

        qualifier = (
            os.environ.get("DOMAIN")
            or os.environ.get("SAGA_NAME")
            or os.environ.get("PROJECTOR_NAME")
            or ""
        )

        if qualifier:
            socket_path = f"{base_path}/{service_name}-{qualifier}.sock"
        else:
            socket_path = f"{base_path}/{service_name}.sock"

        os.makedirs(os.path.dirname(socket_path), exist_ok=True)

        if os.path.exists(socket_path):
            os.remove(socket_path)

        return ("uds", f"unix:{socket_path}")

    return ("tcp", resolve_bind_address())
