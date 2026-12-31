"""A process for tests/router/test_child.py that something holds when it is told
to stop. Unless ``<held>`` says otherwise, its handler says that it was entered (a
file at the path given), and waits for good. What it has printed and logged by
then is still in buffers.

Run as ``python -m tests.router.child_stuck <how> <entered> <grace> [<held>]``
from the repository root, ``<how>`` ``child`` (:func:`angzarr.child.run_child`)
or ``run`` (:meth:`ComponentHost.run <angzarr.ComponentHost.run>`). With
``full``, ``crash`` and ``early`` the pipes that its output goes to, which nobody
reads, are filled: whoever writes there next is held. ``full``: by the handler,
before it waits; ``crash``: by the handler, which then crashes; ``early``: before
the host starts. With ``main`` the main thread is held as the host says that it
started, where Python runs no signal handler. With ``fork`` the handler forks,
does not wait, and fails unless SIGTERM ends the fork and is not told to this
process.
"""

from __future__ import annotations

import ctypes
import logging
import logging.handlers
import os
import signal
import sys
import threading
from pathlib import Path

from angzarr import ComponentHost, configure_logging
from angzarr.child import SOCKET_ENV, run_child
from angzarr.router import ProjectorDispatch

from .contract import TEST_PROGRAM_VERSION, described
from .hand import INCREASED


def fill(fd: int) -> None:
    """Fill the pipe ``fd`` to its last byte."""
    os.set_blocking(fd, False)
    try:
        while True:
            os.write(fd, b"." * 4096)
    except BlockingIOError:
        pass
    try:
        while True:
            os.write(fd, b".")
    except BlockingIOError:
        os.set_blocking(fd, True)


def fill_pipes() -> None:
    fill(1)
    fill(2)


class HoldsTheThread(logging.Handler):
    """Waits for a lock of the C library's that this thread holds."""

    def emit(self, _record):
        lock = ctypes.create_string_buffer(64)
        ctypes.CDLL(None).pthread_mutex_lock(lock)
        ctypes.CDLL(None).pthread_mutex_lock(lock)


def fork() -> None:
    forked = os.fork()
    if not forked:
        if signal.set_wakeup_fd(-1) == -1:
            os.kill(os.getpid(), signal.SIGTERM)
        os._exit(1)
    _pid, status = os.waitpid(forked, 0)
    if os.waitstatus_to_exitcode(status) != -signal.SIGTERM:
        raise RuntimeError("a signal to the fork stops this process, or nobody")


def stuck(entered: Path, held: str) -> ProjectorDispatch:
    def fold(_view, _event, _ctx):
        if held == "fork":
            return fork()
        if held in ("full", "crash"):
            fill_pipes()
        if held == "crash":
            entered.touch()
            raise KeyError("crashed")
        print("printed by the handler")
        logging.getLogger("stuck").warning("logged by the handler")
        entered.touch()
        threading.Event().wait()

    return ProjectorDispatch("stuck", dict).on_event(INCREASED, fold)


def main() -> None:
    how, entered, grace, *given = sys.argv[1:]
    held = "".join(given)
    # A process that a shell starts in the background ignores it.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    # As an application that batches its log: nothing is written before the
    # buffer is flushed.
    target = logging.StreamHandler()
    logging.getLogger("stuck").addHandler(
        logging.handlers.MemoryHandler(100, target=target)
    )
    host = ComponentHost(program_version=TEST_PROGRAM_VERSION)
    host.add_projector(*described(stuck(Path(entered), held)))
    if held == "early":
        configure_logging()
        fill_pipes()
    if held == "main":
        logging.basicConfig(level=logging.INFO, handlers=[HoldsTheThread()])
    if how == "child":
        run_child(host, grace=float(grace))
    else:
        host.run(f"unix:{os.environ[SOCKET_ENV]}", grace=float(grace))


if __name__ == "__main__":
    main()
