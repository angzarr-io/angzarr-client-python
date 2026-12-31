"""The one event loop that the ``async def`` functions of a projector and a
reactor run on. A function that blocks there holds all the others; a plain one
has a thread of its own."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Coroutine

_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None


def _running() -> asyncio.AbstractEventLoop:
    """The loop, started with the first function that needs it, on a thread that
    keeps no process alive."""
    global _loop
    with _lock:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            threading.Thread(
                target=_loop.run_forever, name="angzarr-async", daemon=True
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
