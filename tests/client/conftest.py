"""pytest configuration for the client-surface and parity feature tiers.

Scenarios the client cannot satisfy yet are strict xfail with the reason, so
one that starts passing fails the run until it is taken off this list.

A divergence is a scenario where Python does something other than the spec
says: its steps assert what Python actually does, and the scenario carries
the ``divergence`` mark naming it (``divergence_*``) and the reason, so
``pytest -m divergence`` lists every one. Like the spec runners' tag tables,
the table is keyed by scenario ID.
"""

from __future__ import annotations

import pytest

from tests.conftest import SCENARIO_IDS_ATTR

PENDING = {
    "C-0336": "angzarr_client exposes no connect-timeout option on connect()",
    "C-0337": "angzarr_client exposes no keep-alive option on connect()",
    "C-0206": (
        "the client's own timeout is a bare DEADLINE_EXCEEDED, not keyed "
        "ANGZARR_REASON_DEADLINE_PASSED with its deadline (decision 14.156)"
    ),
}

DIVERGENCES: dict[str, tuple[str, str]] = {}


def _scenario_ids(item) -> frozenset:
    """The scenario ids (@C-NNNN) of the scenario ``item`` runs, recorded by
    tests/conftest.py's pytest_bdd_apply_tag (they are not pytest marks)."""
    return getattr(getattr(item, "function", None), SCENARIO_IDS_ATTR, frozenset())


def pytest_collection_modifyitems(items):
    for item in items:
        tags = _scenario_ids(item)
        for tag, reason in PENDING.items():
            if tag in tags:
                item.add_marker(
                    pytest.mark.xfail(strict=True, reason=f"pending ({tag}): {reason}")
                )
        for tag, (name, reason) in DIVERGENCES.items():
            if tag in tags:
                item.add_marker(pytest.mark.divergence(name, reason=f"{tag}: {reason}"))
