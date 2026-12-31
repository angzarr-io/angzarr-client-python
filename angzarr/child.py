"""Serve a ComponentHost as a child process of an in-app angzarr runtime.

angzarr-embedded (the Rust runtime that runs inside an application) launches
a business process written in Python as a child process and talks to it
over gRPC on a Unix socket. The child is an ordinary
:class:`~angzarr.host.ComponentHost`; :func:`run_child` adds the
launch contract, angzarr-project's ``docs/design/child-protocol.md``
(decisions 14.59, 14.62, 14.63 and 14.80),
the same for every language:

- The socket path is ``socket_path`` when given, else the ``ANGZARR_SOCKET``
  environment variable, made absolute: the host chose it, and the child
  names it back nowhere. A child given neither, or a path that is not UTF-8,
  binds nothing and fails to start (:class:`~angzarr.host.
  ConfigurationError`, ``CHILD_SOCKET_UNSET`` or ``CHILD_SOCKET_NOT_UTF8``).
- Readiness is health: the host asks ``grpc.health.v1`` on the path for
  ``angzarr-readiness`` until it answers SERVING, then calls
  ``ComponentService.Describe`` and the component's kind service. The host
  registers that name, ``angzarr-liveness`` and the overall ``""`` before it
  serves (:mod:`angzarr.readiness`).
- Stdout carries no protocol: logs and any stray ``print`` go to stderr,
  because :func:`run_child` points file descriptor 1 at stderr before it
  starts the host.
- The child serves until its stdin reaches end of file (the host closed it
  or exited) or it receives SIGTERM or SIGINT, reading and discarding
  anything given on stdin. It then reports itself not ready, stops the host
  gracefully, removes the socket file and returns. When a handler outlives
  the grace, or its output is not read, it does not return, but ends the process
  with status 0 (:meth:`~angzarr.host.ComponentHost.run`).
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys

from . import _log_fields as log_fields
from .error_codes import codes, keys
from .host import ComponentHost, ConfigurationError
from .proto.io.angzarr.transport.embedded.v1 import child_protocol_pb2

_log = logging.getLogger(__name__)

#: The child launch protocol's constants: the spec's, read from the
#: ``(child_protocol)`` option of the local-process transport's
#: child_protocol.proto (decision 14.64), never typed here.
_PROTOCOL = child_protocol_pb2.DESCRIPTOR.GetOptions().Extensions[
    child_protocol_pb2.child_protocol
]

#: The environment variable naming the socket path the parent chose.
SOCKET_ENV = _PROTOCOL.socket_env

#: The longest socket path a host gives, in bytes.
MAX_SOCKET_PATH_BYTES = _PROTOCOL.max_socket_path_bytes

_UNIX = "unix:"


def resolve_socket_path(given: str | None = None) -> str:
    """The absolute socket path a child binds: ``given``, else
    ``$ANGZARR_SOCKET``. Neither is ``CHILD_SOCKET_UNSET``; a path that is
    not UTF-8 is ``CHILD_SOCKET_NOT_UTF8``: the child serves nothing."""
    path = given or os.environ.get(SOCKET_ENV)
    if not path:
        raise ConfigurationError(
            codes.CHILD_SOCKET_UNSET, details={keys.INPUT: SOCKET_ENV}
        )
    path = os.path.abspath(path)
    try:
        path.encode()
    except UnicodeEncodeError:
        raise ConfigurationError(
            codes.CHILD_SOCKET_NOT_UTF8,
            details={keys.INPUT: path.encode(errors="surrogateescape").hex()},
        ) from None
    return path


def _stdin_ends() -> None:
    """Return once stdin reaches end of file (or cannot be read)."""
    with contextlib.suppress(OSError):
        while os.read(0, 4096):
            pass


def run_child(
    host: ComponentHost,
    *,
    socket_path: str | None = None,
    grace: float = 5.0,
) -> None:
    """Serve ``host`` on a Unix socket under the child-process contract
    (the module docstring): serve until stdin closes or SIGTERM / SIGINT,
    then stop within ``grace`` seconds."""
    address = _UNIX + resolve_socket_path(socket_path)
    # Everything written to file descriptor 1 from here on (logs, stray
    # prints) goes to stderr: stdout carries no protocol.
    sys.stdout.flush()
    os.dup2(2, 1)
    with host._ending_in_time(grace, until=_stdin_ends) as wait_until_told:
        try:
            address = host.start(address)
            _log.info("child_started", extra={log_fields.ADDRESS: address})
            wait_until_told()
        finally:
            host.stop(grace)
