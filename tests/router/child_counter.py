"""A child process for tests/router/test_child.py: the handler-contract
tier's counter aggregate under :func:`angzarr_client.child.run_child`.

Run as ``python -m tests.router.child_counter`` from the repository root.
"""

from __future__ import annotations

from angzarr_client import ComponentHost, configure_logging
from angzarr_client.child import run_child
from angzarr_client.router import Router

from .contract import TEST_PROGRAM_VERSION, counter_aggregate, described


def main() -> None:
    configure_logging()
    host = ComponentHost(Router(), program_version=TEST_PROGRAM_VERSION)
    host.add_aggregate(*described(counter_aggregate([])))
    run_child(host)


if __name__ == "__main__":
    main()
