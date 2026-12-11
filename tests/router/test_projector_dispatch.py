"""Binds the handler-contract tier's ``projector_dispatch.feature`` to this
package's router, as angzarr-router-conformance's ``tests/projector.rs``
binds it to Rust's.

Why it exists: every delivered event of a declared aggregate folds into one
projection, and a run from an aggregate the projector does not list folds
nothing (there is no wildcard aggregate, decision 14.53).
"""

from __future__ import annotations

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from . import contract as fx

scenarios(str(fx.FIXTURE.parent / "projector_dispatch.feature"))


class World:
    def __init__(self) -> None:
        self.aggregates: tuple[str, ...] = ()
        self.answer = None

    def count(self) -> int:
        assert self.answer is not None, "a run was dispatched"
        return fx.projected_count(self.answer)


@pytest.fixture
def world() -> World:
    return World()


@given("a counter projection")
def _counter_projection(world):
    world.aggregates = ("counter",)


@when(
    parsers.re(r'(?P<n>\d+) events are delivered in aggregate "(?P<aggregate>[^"]*)"')
)
def _delivered(world, n, aggregate):
    projector = fx.counter_projector(*world.aggregates)
    world.answer = projector.project(fx.delivery(aggregate, int(n)))


@then(parsers.re(r"the projection records (?P<n>\d+) events?"))
def _records(world, n):
    assert world.count() == int(n), "every delivered event folds into one projection"


@then("the projection records nothing")
def _records_nothing(world):
    assert world.count() == 0, "an undeclared aggregate folds nothing"
