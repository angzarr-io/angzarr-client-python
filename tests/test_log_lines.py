"""Each line that the library logs is a stable key and named fields.

Why it exists: an alarm or a search on a log goes by the key and by the fields.
A value inside the text makes each line another one; a field that a log record
has itself (``name``, ``args``, ``message``) makes ``logging`` raise where the
line is written, in the middle of a failure most often.
"""

from __future__ import annotations

import ast
import logging
import re
from pathlib import Path

import pytest

import angzarr
from angzarr import _log_fields as log_fields
from angzarr.proto.io.angzarr.v1 import types_pb2

PACKAGE = Path(angzarr.__file__).parent
WRITES = {"debug", "info", "warning", "error", "exception", "critical", "log"}

# Each key, and its fields, by the names that angzarr-project's
# docs/design/logging.md section 2 has: what who reads the log goes by.
LINES = {
    "applier_escaped": {*log_fields.PLACE},
    "async_loop_left": set(),
    "child_started": {"angzarr.listen"},
    "dispatch_failed": set(),
    "error_shortened": {"error.type", "exception.message"},
    "event_without_handler": {"angzarr.message.type"},
    "handler_escaped": {*log_fields.PLACE},
    "readiness_probe_failed": {"angzarr.probe"},
    "readiness_probe_panicked": {"angzarr.probe"},
    "readiness_probe_timed_out": {"angzarr.probe"},
    "server_shutdown": {"angzarr.services"},
    "server_started": {"angzarr.listen", "angzarr.services"},
    "validation_rejected": {
        "error.type",
        "angzarr.field",
        "angzarr.predicate",
        "rpc.status_code",
    },
}


def _modules():
    for path in sorted(PACKAGE.rglob("*.py")):
        if "proto" not in path.relative_to(PACKAGE).parts:
            yield path, ast.parse(path.read_text())


def _lines() -> list[ast.Call]:
    return [
        node
        for _path, tree in _modules()
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in WRITES
        and "log" in ast.unparse(node.func.value).lower()
    ]


def _name(key: ast.expr) -> str:
    assert isinstance(key, ast.Attribute) and ast.unparse(key.value) == "log_fields"
    return getattr(log_fields, key.attr)


def _fields(line: ast.Call) -> list[str]:
    """Its fields; a name that is not one of ``_log_fields`` fails here."""
    extra = {word.arg: word.value for word in line.keywords}.get("extra")
    if isinstance(extra, ast.Name):
        assert extra.id == "place"  # What log_fields.place answers.
        return [*log_fields.PLACE]
    return [] if extra is None else [_name(key) for key in extra.keys]


@pytest.mark.parametrize("line", _lines(), ids=lambda line: ast.unparse(line)[:60])
def test_a_line_is_a_key_and_fields_that_no_record_has(line):
    (key,) = map(ast.literal_eval, line.args)
    assert re.fullmatch("[a-z]+(_[a-z]+)+", key)
    assert {word.arg for word in line.keywords} <= {"extra", "exc_info"}
    fields = dict.fromkeys(_fields(line))
    # An exception that goes with the line has its own text.
    given = {word.arg for word in line.keywords}
    assert not ("exc_info" in given and "exception.message" in fields)
    assert all("." in field for field in fields)
    # Raises for a name that a record has.
    logging.getLogger("any").makeRecord("any", 0, "", 0, key, (), None, extra=fields)


def test_a_place_has_what_is_known_of_it():
    cover = types_pb2.Cover(aggregate="order")
    assert log_fields.place(None) == {}
    assert log_fields.place(cover, 0) == {
        "angzarr.aggregate": "order",
        "angzarr.event.sequence": 0,
    }
    cover.root.value = bytes(range(16))
    assert log_fields.place(cover) == {
        "angzarr.aggregate": "order",
        "angzarr.root": "00010203-0405-0607-0809-0a0b0c0d0e0f",
    }
    cover.root.value = b"\x01\x02"
    assert log_fields.place(cover)["angzarr.root"] == "0102"


def test_the_lines_are_these():
    assert {ast.literal_eval(line.args[0]): {*_fields(line)} for line in _lines()} == (
        LINES
    )


def test_each_module_logs_under_its_own_name_and_none_configures_or_prints():
    for path, tree in _modules():
        calls = [ast.unparse(n) for n in ast.walk(tree) if isinstance(n, ast.Call)]
        named = [call for call in calls if call.startswith("logging.getLogger")]
        assert set(named) <= {"logging.getLogger(__name__)"}, path
        assert not [call for call in calls if call.startswith("print(")], path
        if path.name != "server.py":
            assert not [call for call in calls if "basicConfig" in call], path
