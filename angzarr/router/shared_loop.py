"""The one event loop that the ``async def`` functions of a projector and a
reactor run on. A function that blocks there holds all the others; a plain one
has a thread of its own. The loop is everyone's, so nothing that one of them does or
starts ends it."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import Coroutine

_log = logging.getLogger(__name__)

_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None


def _serve(loop: asyncio.AbstractEventLoop) -> None:
    """Run ``loop`` for good. An exit or an interrupt in a task or a callback that
    a function started ends its run, and so does the loop's own ``stop``: it runs
    on, with all that waits there."""
    while True:
        escaped = None
        try:
            loop.run_forever()
        except BaseException as exc:  # noqa: BLE001 - whatever it is, the loop runs on
            escaped = exc
        # A log handler that fails ends it no more than they do.
        with contextlib.suppress(Exception):
            _log.error("async_loop_left", exc_info=escaped)


def _running() -> asyncio.AbstractEventLoop:
    """The loop, started with the first function that needs it, on a thread that
    keeps no process alive."""
    global _loop
    with _lock:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            threading.Thread(
                target=_serve, args=(_loop,), name="angzarr-async", daemon=True
            ).start()
        return _loop


async def _outcome(coroutine: Coroutine) -> tuple[object, BaseException | None]:
    """What ``coroutine`` answers, or what it ends with. An exit or an interrupt
    is kept from the loop, which it would end."""
    try:
        return await coroutine, None
    except BaseException as escaped:  # noqa: BLE001 - raised where it is waited for
        return None, escaped


def run(coroutine: Coroutine):
    """What ``coroutine`` answers, waited for on this thread; what it ends with
    otherwise is raised here. It sees this thread's context."""
    waited = asyncio.run_coroutine_threadsafe(_outcome(coroutine), _running())
    answer, escaped = waited.result()
    if escaped is not None:
        raise escaped
    return answer
