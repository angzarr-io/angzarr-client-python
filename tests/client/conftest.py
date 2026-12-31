"""pytest configuration for the client-surface and parity feature tiers.

A divergence is a scenario where Python does something other than the spec
says: its steps assert what Python actually does, and the scenario carries
the ``divergence`` mark naming it (``divergence_*``) and the reason, so
``pytest -m divergence`` lists every one. Like the spec runners' tag tables,
the table is keyed by scenario ID.
"""

from __future__ import annotations

import pytest

from tests.conftest import scenario_ids

DIVERGENCES: dict[str, tuple[str, str]] = {}


def pytest_collection_modifyitems(items):
    for item in items:
        for tag in scenario_ids(item) & DIVERGENCES.keys():
            name, reason = DIVERGENCES[tag]
            item.add_marker(pytest.mark.divergence(name, reason=f"{tag}: {reason}"))
