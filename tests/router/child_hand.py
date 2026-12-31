"""A child process for tests/router/test_hand_child.py: one component
written by hand (a dispatch table from tests/router/hand.py and a descriptor
from :func:`angzarr.describe`, no generated code) under
:func:`angzarr.child.run_child`.

Run as ``python -m tests.router.child_hand <kind>`` from the repository root,
``<kind>`` one of aggregate, policy, projector,
reactor.
"""

from __future__ import annotations

import sys

from angzarr import ComponentHost, configure_logging, describe
from angzarr.child import run_child

from .contract import TEST_PROGRAM_VERSION, counter_aggregate
from .hand import booking, reserving, totals


def host(kind: str) -> ComponentHost:
    """The host of the hand-written component of ``kind``."""
    table = {
        "aggregate": lambda: counter_aggregate([]),
        "policy": reserving,
        "projector": totals,
        "reactor": booking,
    }[kind]()
    descriptor = describe(table, program_version=TEST_PROGRAM_VERSION)
    host = ComponentHost(program_version=TEST_PROGRAM_VERSION)
    return getattr(host, f"add_{kind}")(table, descriptor)


def main() -> None:
    configure_logging()
    run_child(host(sys.argv[1]))


if __name__ == "__main__":
    main()
