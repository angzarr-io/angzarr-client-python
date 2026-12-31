"""A process for tests/router/test_child.py whose handler never returns: it
says that it was entered (a line at the path given), and waits for good. What
it has printed and logged by then is still in buffers.

Run as ``python -m tests.router.child_stuck <how> <entered> <grace>`` from the
repository root, ``<how>`` ``child`` (:func:`angzarr_client.child.run_child`)
or ``run`` (:meth:`ComponentHost.run <angzarr_client.ComponentHost.run>`).
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import threading
from pathlib import Path

from angzarr_client import ComponentHost
from angzarr_client.child import SOCKET_ENV, run_child
from angzarr_client.router import ProjectorDispatch

from .contract import TEST_PROGRAM_VERSION, described
from .hand import INCREASED


def stuck(entered: Path) -> ProjectorDispatch:
    def fold(_view, _event, _ctx):
        print("printed by the handler")
        logging.getLogger("stuck").warning("logged by the handler")
        entered.touch()
        threading.Event().wait()

    return ProjectorDispatch("stuck", dict).on_event(INCREASED, fold)


def main() -> None:
    how, entered, grace = sys.argv[1:]
    # As an application that batches its log: nothing is written before the
    # buffer is flushed.
    target = logging.StreamHandler()
    logging.getLogger("stuck").addHandler(
        logging.handlers.MemoryHandler(100, target=target)
    )
    host = ComponentHost(program_version=TEST_PROGRAM_VERSION)
    host.add_projector(*described(stuck(Path(entered))))
    if how == "child":
        run_child(host, grace=float(grace))
    else:
        host.run(f"unix:{os.environ[SOCKET_ENV]}", grace=float(grace))


if __name__ == "__main__":
    main()
