"""Endpoint resolution and gRPC channel target construction."""

import grpc
import pytest

from angzarr_client.client import (
    _CHANNEL_OPTIONS,
    TransportMode,
    _create_channel,
    resolve_ch_endpoint,
)

_ENV_VARS = ("ANGZARR_MODE", "ANGZARR_UDS_BASE", "ANGZARR_NAMESPACE", "ANGZARR_CH_PORT")


@pytest.fixture
def clean_env(monkeypatch):
    for var in _ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


class TestResolveChEndpoint:
    def test_unset_mode_defaults_to_distributed_dns(self, clean_env) -> None:
        assert resolve_ch_endpoint("player") == "ch-player.angzarr.svc:1310"

    def test_standalone_default_socket_path(self, clean_env) -> None:
        assert (
            resolve_ch_endpoint("player", TransportMode.STANDALONE)
            == "/tmp/angzarr/ch-player.sock"
        )

    def test_standalone_mode_from_env(self, clean_env) -> None:
        clean_env.setenv("ANGZARR_MODE", "standalone")
        clean_env.setenv("ANGZARR_UDS_BASE", "/run/az")
        assert resolve_ch_endpoint("table") == "/run/az/ch-table.sock"

    def test_distributed_namespace_from_env(self, clean_env) -> None:
        clean_env.setenv("ANGZARR_NAMESPACE", "poker-prod")
        assert (
            resolve_ch_endpoint("hand", TransportMode.DISTRIBUTED)
            == "ch-hand.poker-prod.svc:1310"
        )

    def test_distributed_port_from_env(self, clean_env) -> None:
        clean_env.setenv("ANGZARR_CH_PORT", "9443")
        assert (
            resolve_ch_endpoint("hand", TransportMode.DISTRIBUTED)
            == "ch-hand.angzarr.svc:9443"
        )

    def test_distributed_explicit_namespace_argument(self, clean_env) -> None:
        assert (
            resolve_ch_endpoint("hand", TransportMode.DISTRIBUTED, namespace="qa")
            == "ch-hand.qa.svc:1310"
        )


@pytest.fixture
def channel_calls(monkeypatch):
    """Record the targets and credentials handed to grpc channel factories,
    and hold every channel to its own subchannels (``_CHANNEL_OPTIONS``)."""
    calls: list[tuple] = []
    creds = object()

    def insecure(target, options):
        assert options == _CHANNEL_OPTIONS
        calls.append(("insecure", target))

    def secure(target, c, options):
        assert options == _CHANNEL_OPTIONS
        calls.append(("secure", target, c))

    monkeypatch.setattr(grpc, "insecure_channel", insecure)
    monkeypatch.setattr(grpc, "secure_channel", secure)
    monkeypatch.setattr(grpc, "ssl_channel_credentials", lambda: creds)
    return calls, creds


def test_every_channel_keeps_its_own_subchannels():
    # Why: gRPC shares subchannels process-wide by address, so without a
    # local pool a new client to an endpoint that just failed inherits the
    # failed connection's reconnect backoff and fails fast while the server
    # is up again (parity/client/connection.feature: a new connection is
    # independent of a failed one).
    assert ("grpc.use_local_subchannel_pool", 1) in _CHANNEL_OPTIONS


class TestCreateChannel:
    def test_relative_path_becomes_unix_uri_without_authority(
        self, channel_calls
    ) -> None:
        calls, _ = channel_calls
        _create_channel("./run/ch.sock")
        assert calls == [("insecure", "unix:./run/ch.sock")]

    def test_absolute_path_becomes_unix_uri_with_empty_authority(
        self, channel_calls
    ) -> None:
        calls, _ = channel_calls
        _create_channel("/tmp/angzarr/ch.sock")
        assert calls == [("insecure", "unix:///tmp/angzarr/ch.sock")]

    def test_unix_uri_passes_through(self, channel_calls) -> None:
        calls, _ = channel_calls
        _create_channel("unix:///tmp/x.sock")
        assert calls == [("insecure", "unix:///tmp/x.sock")]

    def test_https_uses_tls_channel_with_system_roots(self, channel_calls) -> None:
        calls, creds = channel_calls
        _create_channel("https://api.example.com:443")
        assert calls == [("secure", "api.example.com:443", creds)]

    def test_https_strips_only_trailing_slashes(self, channel_calls) -> None:
        calls, creds = channel_calls
        _create_channel("https://SANDBOX/")
        _create_channel("https://api.example.com:443/ ")
        assert calls == [
            ("secure", "SANDBOX", creds),
            ("secure", "api.example.com:443/ ", creds),
        ]

    def test_http_uses_insecure_channel_without_scheme(self, channel_calls) -> None:
        calls, _ = channel_calls
        _create_channel("http://SANDBOX/")
        _create_channel("http://localhost:1310/ ")
        assert calls == [
            ("insecure", "SANDBOX"),
            ("insecure", "localhost:1310/ "),
        ]

    def test_bare_host_port_is_tcp(self, channel_calls) -> None:
        calls, _ = channel_calls
        _create_channel("localhost:1310")
        assert calls == [("insecure", "localhost:1310")]
