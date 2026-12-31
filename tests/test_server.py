"""Tests for angzarr.server common utilities."""

from __future__ import annotations

import json
import logging
import os
import types
from datetime import UTC, datetime
from pathlib import Path

import pytest

from angzarr import server as srv


@pytest.fixture(autouse=True)
def _clear_env(monkeypatch):
    for k in (
        "TRANSPORT_TYPE",
        "UDS_BASE_PATH",
        "SERVICE_NAME",
        "DOMAIN",
        "SAGA_NAME",
        "PROJECTOR_NAME",
        "PORT",
    ):
        monkeypatch.delenv(k, raising=False)


class TestGetTransportConfig:
    def test_default_tcp_default_port(self) -> None:
        transport, address = srv.get_transport_config()
        assert transport == "tcp"
        assert address == "[::]:50052"

    def test_tcp_custom_port(self, monkeypatch) -> None:
        monkeypatch.setenv("PORT", "6000")
        transport, address = srv.get_transport_config()
        assert transport == "tcp"
        assert address == "[::]:6000"

    def test_uds_without_qualifier(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setenv("TRANSPORT_TYPE", "uds")
        monkeypatch.setenv("UDS_BASE_PATH", str(tmp_path))
        transport, address = srv.get_transport_config()
        assert transport == "uds"
        assert address == f"unix:{tmp_path}/business.sock"

    def test_uds_with_domain_qualifier(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setenv("TRANSPORT_TYPE", "uds")
        monkeypatch.setenv("UDS_BASE_PATH", str(tmp_path))
        monkeypatch.setenv("SERVICE_NAME", "business")
        monkeypatch.setenv("DOMAIN", "orders")
        _, address = srv.get_transport_config()
        assert address == f"unix:{tmp_path}/business-orders.sock"

    def test_uds_saga_name_fallback(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setenv("TRANSPORT_TYPE", "uds")
        monkeypatch.setenv("UDS_BASE_PATH", str(tmp_path))
        monkeypatch.setenv("SERVICE_NAME", "saga")
        monkeypatch.setenv("SAGA_NAME", "order-fulfillment")
        _, address = srv.get_transport_config()
        assert address == f"unix:{tmp_path}/saga-order-fulfillment.sock"

    def test_uds_projector_name_fallback(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setenv("TRANSPORT_TYPE", "uds")
        monkeypatch.setenv("UDS_BASE_PATH", str(tmp_path))
        monkeypatch.setenv("SERVICE_NAME", "projector")
        monkeypatch.setenv("PROJECTOR_NAME", "output")
        _, address = srv.get_transport_config()
        assert address == f"unix:{tmp_path}/projector-output.sock"

    def test_uds_removes_stale_socket(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setenv("TRANSPORT_TYPE", "uds")
        monkeypatch.setenv("UDS_BASE_PATH", str(tmp_path))
        stale = tmp_path / "business.sock"
        stale.write_text("stale")
        assert stale.exists()
        srv.get_transport_config()
        assert not stale.exists()

    def test_uds_creates_parent_directory(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setenv("TRANSPORT_TYPE", "uds")
        nested = tmp_path / "nested" / "sockets"
        monkeypatch.setenv("UDS_BASE_PATH", str(nested))
        srv.get_transport_config()
        assert nested.is_dir()

    def test_transport_type_case_insensitive(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setenv("TRANSPORT_TYPE", "UDS")
        monkeypatch.setenv("UDS_BASE_PATH", str(tmp_path))
        transport, _ = srv.get_transport_config()
        assert transport == "uds"

    # Audit #77: ANGZARR_BIND_ADDRESS overrides the default
    # `[::]:{port}` composition.

    def test_bind_address_env_override(self, monkeypatch) -> None:
        monkeypatch.setenv(srv.ENV_BIND_ADDRESS, "0.0.0.0:9090")
        transport, address = srv.get_transport_config()
        assert transport == "tcp"
        assert address == "0.0.0.0:9090"

    def test_bind_address_env_override_ignores_port(self, monkeypatch) -> None:
        # When ANGZARR_BIND_ADDRESS is set, PORT is irrelevant.
        monkeypatch.setenv("PORT", "6000")
        monkeypatch.setenv(srv.ENV_BIND_ADDRESS, "127.0.0.1:7777")
        _, address = srv.get_transport_config()
        assert address == "127.0.0.1:7777"

    def test_bind_address_uds_unaffected(self, monkeypatch, tmp_path) -> None:
        # UDS path doesn't read the bind-address override.
        monkeypatch.setenv("TRANSPORT_TYPE", "uds")
        monkeypatch.setenv("UDS_BASE_PATH", str(tmp_path))
        monkeypatch.setenv(srv.ENV_BIND_ADDRESS, "0.0.0.0:9090")
        transport, address = srv.get_transport_config()
        assert transport == "uds"
        assert address.startswith("unix:")


class TestUdsDefaultBasePath:
    """Without ``UDS_BASE_PATH`` the socket lives under ``/tmp/angzarr``. The
    module's filesystem calls are recorded rather than performed, so the test
    never touches a real ``/tmp/angzarr``."""

    @pytest.fixture
    def fs(self, monkeypatch):
        made: list[tuple[str, bool]] = []
        removed: list[str] = []
        fake_path = types.SimpleNamespace(
            dirname=os.path.dirname, exists=lambda path: True
        )
        fake_os = types.SimpleNamespace(
            environ=os.environ,
            path=fake_path,
            makedirs=lambda path, exist_ok=False: made.append((path, exist_ok)),
            remove=removed.append,
        )
        monkeypatch.setattr(srv, "os", fake_os)
        return made, removed

    def test_socket_defaults_under_tmp_angzarr(self, monkeypatch, fs) -> None:
        monkeypatch.setenv("TRANSPORT_TYPE", "uds")
        monkeypatch.setenv("DOMAIN", "orders")
        made, removed = fs
        assert srv.get_transport_config() == (
            "uds",
            "unix:/tmp/angzarr/business-orders.sock",
        )
        assert made == [("/tmp/angzarr", True)]
        assert removed == ["/tmp/angzarr/business-orders.sock"]


class TestResolveBindAddress:
    """Audit #77: helper exposed at the crate root for symmetry with
    Rust's ``resolve_bind_address``."""

    def test_default_is_dual_stack(self, monkeypatch) -> None:
        monkeypatch.delenv(srv.ENV_BIND_ADDRESS, raising=False)
        monkeypatch.delenv("PORT", raising=False)
        assert srv.resolve_bind_address() == "[::]:50052"

    def test_default_with_explicit_port(self, monkeypatch) -> None:
        monkeypatch.delenv(srv.ENV_BIND_ADDRESS, raising=False)
        monkeypatch.delenv("PORT", raising=False)
        assert srv.resolve_bind_address(8080) == "[::]:8080"

    def test_port_env_beats_default_port_arg(self, monkeypatch) -> None:
        monkeypatch.delenv(srv.ENV_BIND_ADDRESS, raising=False)
        monkeypatch.setenv("PORT", "6000")
        # PORT env overrides default_port arg when no full address is set.
        assert srv.resolve_bind_address(50052) == "[::]:6000"

    def test_env_override_verbatim_ipv4(self, monkeypatch) -> None:
        monkeypatch.setenv(srv.ENV_BIND_ADDRESS, "127.0.0.1:9090")
        assert srv.resolve_bind_address(50052) == "127.0.0.1:9090"

    def test_env_override_verbatim_ipv6(self, monkeypatch) -> None:
        monkeypatch.setenv(srv.ENV_BIND_ADDRESS, "[::1]:8080")
        assert srv.resolve_bind_address(50052) == "[::1]:8080"

    def test_env_override_supersedes_port(self, monkeypatch) -> None:
        # Both set: full address wins; PORT is ignored.
        monkeypatch.setenv("PORT", "6000")
        monkeypatch.setenv(srv.ENV_BIND_ADDRESS, "0.0.0.0:1234")
        assert srv.resolve_bind_address() == "0.0.0.0:1234"


@pytest.fixture
def lines(capsys):
    """What was written to stdout since, a JSON object for each line. The
    logging that was configured before is put back after the test."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    root.handlers = []
    yield lambda: [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    root.handlers = handlers
    root.setLevel(level)


class TestConfigureLogging:
    def test_a_line_is_a_json_object_on_stdout(self, lines) -> None:
        srv.configure_logging()
        before = datetime.now(UTC)
        logging.getLogger("shop").info("order_shipped", extra={"order": 7, "to": "NL"})
        (line,) = lines()
        assert before <= datetime.fromisoformat(line.pop("timestamp"))
        assert line == {
            "level": "info",
            "logger": "shop",
            "event": "order_shipped",
            "order": 7,
            "to": "NL",
        }

    def test_an_exception_comes_out_whole(self, lines) -> None:
        srv.configure_logging()
        try:
            raise KeyError("gone")
        except KeyError as exc:
            logging.getLogger("shop").error("order_failed", exc_info=exc)
        (line,) = lines()
        stacktrace = line.pop("exception.stacktrace")
        assert stacktrace.startswith("Traceback (most recent call last):")
        assert stacktrace.endswith("KeyError: 'gone'")
        assert (line["exception.type"], line["exception.message"]) == (
            "KeyError",
            "'gone'",
        )

    @pytest.mark.parametrize("fails", [True, False])
    def test_an_exception_without_a_text_has_no_message(self, lines, fails) -> None:
        # One whose text cannot be had must not take the line with it.
        class Mute(Exception):
            def __str__(self) -> str:
                if fails:
                    raise ValueError
                return ""

        srv.configure_logging()
        logging.getLogger("shop").error("order_failed", exc_info=Mute())
        (line,) = lines()
        assert line["exception.type"] == f"{__name__}.{Mute.__qualname__}"
        assert "exception.message" not in line

    def test_it_replaces_what_was_configured_and_twice_is_once(self, lines) -> None:
        # Else each line comes out once more for each handler there was.
        logging.basicConfig(level=logging.CRITICAL, format="plain")
        srv.configure_logging()
        srv.configure_logging()
        logging.getLogger("shop").debug("not_asked_for")
        logging.getLogger("shop").info("said")
        assert [line["event"] for line in lines()] == ["said"]

    def test_a_field_does_not_hide_what_the_line_says_itself(self, lines) -> None:
        # `extra` takes these names: the line would say another time, or key.
        srv.configure_logging()
        logging.getLogger("shop").info("said", extra={"event": "e", "level": 3})
        (line,) = lines()
        assert (line["event"], line["level"]) == ("said", "info")
        assert (line["event_"], line["level_"]) == ("e", 3)

    @pytest.mark.parametrize("names", [("event", "event_"), ("event_", "event")])
    def test_no_field_hides_another(self, lines, names) -> None:
        srv.configure_logging()
        logging.getLogger("shop").info(
            "said", extra=dict(zip(names, "ab", strict=True))
        )
        (line,) = lines()
        assert line["event"] == "said"
        assert {line["event_"], line["event__"]} == {"a", "b"}

    def test_a_field_that_json_has_not_comes_out_as_python_shows_it(
        self, lines
    ) -> None:
        # A line that raises instead is lost, with what it was to tell of.
        srv.configure_logging()
        round_ = []
        round_.append(round_)
        fields = {
            "path": {"at": Path("a")},
            "nan": float("nan"),
            "pairs": {(1, 2): 3},
            "round": round_,
            "text": "caf\xe9\n",
        }
        logging.getLogger("shop").info("said %s", "it", extra=fields)
        (line,) = lines()
        assert line["event"] == "said it"
        assert {name: line[name] for name in fields} == {
            "path": {"at": repr(Path("a"))},
            "nan": "nan",
            "pairs": "{(1, 2): 3}",
            "round": "[[...]]",
            "text": "caf\xe9\n",
        }

    def test_what_cannot_be_shown_is_told_of_in_its_place(self, lines) -> None:
        # Raised into the program, it would fail the work that it logs.
        class Mute:
            def __repr__(self) -> str:
                raise RuntimeError

        deep: list = []
        for _ in range(100_000):
            deep = [deep]
        fields = {"mute": Mute(), "long": 10**5000, "deep": deep, Mute(): 1}
        srv.configure_logging()
        logging.getLogger("shop").info("said %s", Mute(), extra=fields)
        (line,) = lines()
        unshown = "<cannot be shown>"
        assert (line["event"], line["logger"]) == ("said %s", "shop")
        assert {name: line[name] for name in ("mute", "long", "deep")} == {
            "mute": unshown,
            "long": unshown,
            "deep": unshown,
        }
        assert line[unshown] == 1

    def test_a_lone_surrogate_comes_out_as_text_that_every_reader_takes(
        self, capsys, lines
    ) -> None:
        # A file name that is no UTF-8 has them; strict readers of JSON refuse the
        # whole line for its escape.
        srv.configure_logging()
        fields = {"path": ["a\udcff"], "smile": "\U0001f600"}
        logging.getLogger("shop").info("b\ud800", extra=fields)
        written = capsys.readouterr().out
        assert written.isascii()
        line = json.loads(written)
        assert (line["event"], line["path"]) == ("b\\ud800", ["a\\udcff"])
        assert line["smile"] == "\U0001f600"

    def test_the_stack_that_a_line_asks_for_comes_out(self, lines) -> None:
        srv.configure_logging()
        logging.getLogger("shop").info("said", stack_info=True)
        (line,) = lines()
        assert line["stack_info"].startswith("Stack (most recent call last):")
        assert "test_the_stack_that_a_line_asks_for" in line["stack_info"]
