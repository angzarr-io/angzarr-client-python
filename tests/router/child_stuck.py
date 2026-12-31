"""A process for tests/router/test_child.py whose handler never returns, or
whose output nobody reads. Its handler says that it was entered (a file at the
path given), and waits for good. What it has printed and logged by then is still
in buffers.

Run as ``python -m tests.router.child_stuck <how> <entered> <grace> [<pipes>]``
from the repository root, ``<how>`` ``child`` (:func:`angzarr.child.run_child`)
or ``run`` (:meth:`ComponentHost.run <angzarr.ComponentHost.run>`). With
``<pipes>`` the pipes that its output goes to, which nobody reads, are filled:
whoever writes there next is held. ``full``: by the handler, before it waits;
``crash``: by the handler, which then crashes, and does not wait; ``early``:
before the host starts.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import threading
from pathlib import Path

from angzarr import ComponentHost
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


def stuck(entered: Path, pipes: str) -> ProjectorDispatch:
    def fold(_view, _event, _ctx):
        if pipes:
            fill_pipes()
        if pipes == "crash":
            raise KeyError("crashed")
        print("printed by the handler")
        logging.getLogger("stuck").warning("logged by the handler")
        entered.touch()
        threading.Event().wait()

    return ProjectorDispatch("stuck", dict).on_event(INCREASED, fold)


def main() -> None:
    how, entered, grace, *pipes = sys.argv[1:]
    # As an application that batches its log: nothing is written before the
    # buffer is flushed.
    target = logging.StreamHandler()
    logging.getLogger("stuck").addHandler(
        logging.handlers.MemoryHandler(100, target=target)
    )
    host = ComponentHost(program_version=TEST_PROGRAM_VERSION)
    host.add_projector(*described(stuck(Path(entered), "".join(pipes))))
    if pipes == ["early"]:
        fill_pipes()
    if how == "child":
        run_child(host, grace=float(grace))
    else:
        host.run(f"unix:{os.environ[SOCKET_ENV]}", grace=float(grace))


if __name__ == "__main__":
    main()
