"""Environment-driven settings for component processes: logging and the
transport (TCP address or Unix socket) a component host binds. The host
itself is :class:`angzarr.host.ComponentHost`."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime

from . import _log_fields as log_fields

# What a log record has itself; the rest is what its ``extra`` gave it.
_RECORDS_OWN = {*vars(logging.makeLogRecord({})), "message", "asctime", "taskName"}


# What stands in a line for a value that cannot be shown.
_UNSHOWN = "<cannot be shown>"

_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def _tried(show: Callable, *args):
    """``show(*args)``; a line is written, whatever a value in it does."""
    try:
        return show(*args)
    except Exception:  # noqa: BLE001 - whatever it is, the line is written
        return _UNSHOWN


def _shown(value):
    """``value`` if JSON takes it, else as Python shows it, if it can."""
    try:
        return json.loads(json.dumps(value, default=repr, allow_nan=False))
    except Exception:  # noqa: BLE001 - whatever it is, the line is written
        return _tried(repr, value)


def _json(line: dict) -> str:
    """``line`` in ASCII. Half a surrogate pair, which strict readers of JSON
    refuse, comes out as the text of its escape."""
    text = json.dumps(line, ensure_ascii=False)
    mended = _LONE_SURROGATE.sub(lambda lone: rf"\\u{ord(lone[0]):x}", text)
    return json.dumps(line if mended == text else json.loads(mended))


def _exception(exc: BaseException) -> dict[str, str]:
    """Its type, and its text unless there is none or it cannot be had."""
    kind = type(exc)
    builtin = kind.__module__ == "builtins"
    name = kind.__qualname__ if builtin else f"{kind.__module__}.{kind.__qualname__}"
    fields = {"exception.type": name}
    with contextlib.suppress(Exception):
        if text := str(exc):
            fields[log_fields.EXCEPTION_MESSAGE] = text
    return fields


class _JsonLines(logging.Formatter):
    """A record as a JSON object: ``timestamp`` in UTC, ``level``, ``logger``,
    ``event``, its key, of an exception ``exception.type``, its text
    ``exception.message`` and ``exception.stacktrace``, and ``stack_info`` where it
    was asked for; then each field under its name, with an underscore after it if
    that is taken."""

    def format(self, record: logging.LogRecord) -> str:
        at = datetime.fromtimestamp(record.created, UTC)
        line = {
            "timestamp": at.isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "event": _message(record),
        }
        if record.exc_info and record.exc_info[0]:
            line |= _exception(record.exc_info[1])
            shown = _tried(self.formatException, record.exc_info)
            line["exception.stacktrace"] = shown
        if record.stack_info:
            line["stack_info"] = self.formatStack(record.stack_info)
        for name, value in vars(record).items():
            if name not in _RECORDS_OWN:
                free = _tried(str, name)
                while free in line:
                    free += "_"
                line[free] = _shown(value)
        return _json(line)


def _message(record: logging.LogRecord) -> str:
    """Its message with its args in it, or without them if they do not fit."""
    try:
        return record.getMessage()
    except Exception:  # noqa: BLE001 - whatever it is, the line is written
        return _tried(str, record.msg)


def configure_logging() -> None:
    """Write each line that is logged, from info on, to stdout as a JSON object,
    in place of the handlers that the root logger has, which it closes: add one of
    your own after it. For the program to call: the library configures nothing
    itself."""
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
