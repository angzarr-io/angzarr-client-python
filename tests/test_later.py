"""What the library logs is written by a thread of its own.

Why it exists: a logger may hold whoever writes: its output is a pipe that
nobody reads, or another thread holds its lock. Written where it is said, a line
then holds a call, or the host's own loop, for good.
"""

from __future__ import annotations

import contextvars
import logging
import threading

import pytest

from angzarr import _later


@pytest.fixture
def gate():
    """Holds the writing thread, which is at it, until it is set."""
    entered, release = threading.Event(), threading.Event()

    def held():
        entered.set()
        release.wait(20)

    _later.later(held)
    assert entered.wait(5)
    yield release
    release.set()
    assert _later.written(5)


def test_a_line_that_is_held_holds_nobody_and_keeps_its_order(gate):
    lines: list = []
    for n in range(3):
        _later.later(lines.append, n)
    assert not _later.written(0)
    assert lines == []
    gate.set()
    assert _later.written(5)
    assert lines == [0, 1, 2]


def test_lines_past_what_is_kept_are_lost(gate):
    # A pipe that is never read would otherwise take all the memory.
    lines: list = []
    for n in range(_later._KEPT + 1):
        _later.later(lines.append, n)
    gate.set()
    assert _later.written(5)
    assert lines == list(range(_later._KEPT))


@pytest.mark.parametrize("escape", [ValueError, SystemExit])
def test_a_line_that_cannot_be_written_does_not_lose_the_next(escape):
    def fails():
        raise escape

    lines: list = []
    _later.later(fails)
    _later.later(lines.append, "next")
    assert _later.written(5)
    assert lines == ["next"]


def test_a_line_is_written_in_the_context_it_is_said_in():
    # A logger takes the call that it belongs to from there.
    call = contextvars.ContextVar("call", default="none")
    seen: list = []
    call.set("this one")
    _later.later(lambda: seen.append(call.get()))
    assert _later.written(5)
    assert seen == ["this one"]


def test_a_record_says_who_and_where_it_is_of(caplog):
    logger = logging.getLogger("later")
    escaped = KeyError("gone")
    _later.log(logger, logging.DEBUG, "not asked for")
    _later.log(
        logger, logging.WARNING, "100% said", extra={"probe": "p"}, exc_info=escaped
    )
    assert _later.written(5)
    (record,) = caplog.records
    assert (record.getMessage(), record.probe) == ("100% said", "p")
    assert record.exc_info[1] is escaped
    assert record.threadName == threading.current_thread().name
    assert (record.filename, record.funcName) == (
        "test_later.py",
        "test_a_record_says_who_and_where_it_is_of",
    )
