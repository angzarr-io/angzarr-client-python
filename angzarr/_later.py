"""What the library writes for itself, its log lines, on a thread of its own: a
leaf that the router and the host both use. Output that nobody reads holds
whoever writes there next; held here, it holds no call, no event loop and no
stop."""

from __future__ import annotations

import atexit
import contextlib
import contextvars
import logging
import threading
from collections import deque
from collections.abc import Callable
from functools import partial

# How many lines may wait to be written; one more is lost.
_KEPT = 1000

_change = threading.Condition()
_waiting: deque[Callable[[], object]] = deque()
# Whether the thread that writes them is at work.
_writing = False


def later(write: Callable, *args, **fields) -> None:
    """``write(*args, **fields)``, in this thread's context, after all that was
    given before it."""
    global _writing
    line = partial(contextvars.copy_context().run, write, *args, **fields)
    with _change:
        if len(_waiting) == _KEPT:
            return
        _waiting.append(line)
        if not _writing:
            _writing = True
            threading.Thread(target=_write, name="angzarr-log", daemon=True).start()


def log(logger: logging.Logger, level: int, message: str, **about) -> None:
    """``message`` through ``logger``, as its own ``log`` takes it, written
    :func:`later` with the time and the thread of this call. ``about`` is
    ``extra`` and ``exc_info``, an exception."""
    if not logger.isEnabledFor(level):
        return
    escaped = about.get("exc_info")
    info = None if escaped is None else (type(escaped), escaped, escaped.__traceback__)
    path, line, function, _stack = logger.findCaller(stacklevel=2)
    record = logger.makeRecord(
        logger.name, level, path, line, message, (), info, function, about.get("extra")
    )
    later(logger.handle, record)


def _write() -> None:
    global _writing
    while True:
        with _change:
            if not _waiting:
                _writing = False
                _change.notify_all()
                return
            line = _waiting.popleft()
        # A line that cannot be written, to a closed stream say, is lost.
        with contextlib.suppress(BaseException):
            line()


def written(timeout: float) -> bool:
    """Whether all that was given is written within ``timeout`` seconds."""
    with _change:
        return _change.wait_for(lambda: not _writing, timeout)


atexit.register(written, 1.0)
