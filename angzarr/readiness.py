"""The health a component's process reports, and the readiness probes behind it.

``grpc.health.v1.Health`` answers under three names (angzarr-project
docs/design/health.md sections 1 and 2):

- :data:`LIVENESS_SERVICE`: restart me when it is not SERVING. SERVING from
  the start, through a drain;
- :data:`READINESS_SERVICE`: send me nothing while it is not SERVING. It is
  NOT_SERVING until every probe passes, and again once shutdown begins;
- ``""``, the overall status: NOT_SERVING whenever either is.

:func:`run_supervisor` evaluates the probes on a fixed cadence (30 s,
``ANGZARR_READINESS_PROBE_INTERVAL``) with a timeout for each (2 s,
``ANGZARR_READINESS_PROBE_TIMEOUT``) and publishes what they say to every name
that follows readiness. Probes are ``async check() -> bool``: the supervisor is
a task on the host's own event loop.
"""

from __future__ import annotations

import abc
import asyncio
import logging
import os

from .proto.io.angzarr.transport.embedded.v1 import child_protocol_pb2

_PROTOCOL = child_protocol_pb2.DESCRIPTOR.GetOptions().Extensions[
    child_protocol_pb2.child_protocol
]

#: The names health is asked under, the spec's: read from the
#: ``(child_protocol)`` option, never typed here.
LIVENESS_SERVICE = _PROTOCOL.liveness_service
READINESS_SERVICE = _PROTOCOL.readiness_service

DEFAULT_PROBE_INTERVAL = 30.0
"""Default cadence for re-evaluating probes (seconds)."""

DEFAULT_PROBE_TIMEOUT = 2.0
"""Default per-probe timeout (seconds)."""

ENV_INTERVAL = "ANGZARR_READINESS_PROBE_INTERVAL"
ENV_TIMEOUT = "ANGZARR_READINESS_PROBE_TIMEOUT"

from . import _later

_LOG = logging.getLogger(__name__)


def _warn(message: str, **fields: str) -> None:
    """``message`` as a warning, not written on the event loop's thread."""
    _later.log(_LOG, logging.WARNING, message, extra=fields)


def probe_config_from_env() -> tuple[float, float]:
    """Read supervisor cadence + per-probe timeout from env, falling
    back to :data:`DEFAULT_PROBE_INTERVAL` / :data:`DEFAULT_PROBE_TIMEOUT`.

    Same env-var contract as Rust. Bad values (non-numeric) silently
    fall back to defaults — matches Rust's ``.parse::<u64>().ok()``.
    """

    def _read(env_var: str, default: float) -> float:
        raw = os.environ.get(env_var)
        if raw is None or raw == "":
            return default
        try:
            return float(raw)
        except ValueError:
            return default

    return (
        _read(ENV_INTERVAL, DEFAULT_PROBE_INTERVAL),
        _read(ENV_TIMEOUT, DEFAULT_PROBE_TIMEOUT),
    )


class Probe(abc.ABC):
    """Single readiness probe — evaluated once per supervisor tick."""

    @property
    @abc.abstractmethod
    def name(self) -> str:
        """Stable identifier for log lines."""

    @abc.abstractmethod
    async def check(self) -> bool:
        """``True`` when the underlying dependency is currently healthy."""


class TransportSignal:
    """Side of a :class:`TransportProbe` used by the runner to mark
    'bound and serving'.
    """

    def __init__(self) -> None:
        self._bound = False

    def mark_bound(self) -> None:
        self._bound = True

    def is_bound(self) -> bool:
        return self._bound


class TransportProbe(Probe):
    """One-shot transport probe — flipped ``True`` once the listener has
    bound and the server is accepting traffic. From that point its
    result never changes.
    """

    def __init__(self, signal: TransportSignal) -> None:
        self._signal = signal

    @classmethod
    def new(cls) -> tuple[TransportProbe, TransportSignal]:
        signal = TransportSignal()
        return cls(signal), signal

    @property
    def name(self) -> str:
        return "transport"

    async def check(self) -> bool:
        return self._signal.is_bound()


async def run_supervisor(
    probes: list[Probe],
    health_servicer,
    service_names: list[str],
    interval: float,
    timeout: float,
) -> None:
    """Poll every probe on each tick, aggregate (`all_ok` → ``SERVING``,
    else ``NOT_SERVING``), publish to every service name. Loops until
    cancelled.

    ``health_servicer`` is an async ``grpc_health.v1.health.aio.HealthServicer``
    — its ``set(service, status)`` is awaitable.
    """
    from grpc_health.v1 import health_pb2

    SERVING = health_pb2.HealthCheckResponse.SERVING
    NOT_SERVING = health_pb2.HealthCheckResponse.NOT_SERVING

    while True:
        all_ok = True
        for probe in probes:
            # Audit #82: each cause (timeout / probe-raised / probe-returned-
            # False) emits its own warning; there is no aggregate "failed"
            # log on top — the cause warning is sufficient. Exceptions are
            # caught so a misbehaving probe can never kill the supervisor.
            # asyncio.timeout, not wait_for: 3.11's wait_for swallows a
            # cancellation arriving as the probe finishes, and a supervisor
            # that misses its cancellation keeps the host from stopping.
            try:
                async with asyncio.timeout(timeout):
                    ok = await probe.check()
            except TimeoutError:
                _warn("readiness probe timed out", probe=probe.name)
                ok = False
            except Exception as exc:  # noqa: BLE001 — supervisor is hard-isolated
                # Audit #90: align with Rust `warn!(probe, error=%msg,
                # "readiness probe panicked")`. WARN level matches Rust;
                # `_LOG.exception` would have logged at ERROR with a
                # full traceback, asymmetric on alert thresholds.
                _warn("readiness probe panicked", probe=probe.name, error=str(exc))
                ok = False
            else:
                if not ok:
                    _warn("readiness probe failed", probe=probe.name)
            if not ok:
                all_ok = False
        status = SERVING if all_ok else NOT_SERVING
        for name in service_names:
            await health_servicer.set(name, status)
        await asyncio.sleep(interval)
