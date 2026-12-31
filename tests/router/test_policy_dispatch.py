"""Binds the handler-contract tier's ``policy_dispatch.feature`` to this
package's router, as angzarr-router-conformance's ``tests/policy.rs`` binds
it to Rust's.

Why it exists: a policy that did not see where its trigger sits could not say
which event it answers.
"""

from __future__ import annotations

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from . import contract as fx

scenarios(str(fx.FIXTURE.parent / "policy_dispatch.feature"))


@pytest.fixture
def seen() -> list[int]:
    return []


@given(parsers.re(r'an order policy delivering to "(?P<target>[^"]*)"'))
def _order_policy(target):
    pass


@when(parsers.re(r"an Increased event at sequence (?P<at>\d+) is dispatched"))
def _increased_at(seen, at):
    parts = fx.policy_event_source("test.counter.Increased", int(at))
    fx.dispatch(fx.order_policy(seen), parts)


@then(parsers.re(r"the policy handler saw source sequence (?P<at>\d+)"))
def _handler_saw(seen, at):
    assert seen == [int(at)]


def test_an_output_names_the_root_and_its_cause_alone(seen):
    # Its aggregate, ids and correlation are the coordinator's: one that the
    # router filled in would be refused, or worse, taken.
    parts = fx.policy_event_source("test.counter.Increased", 7)
    (answer,) = fx.dispatch(fx.order_policy(seen), parts)
    (output,) = answer.outputs
    assert answer.sequence == fx.seq(7)
    assert output.cover == type(output.cover)(root=fx.uuid_of(fx.RESERVE_ROOT))
    assert output.WhichOneof("body") == "command"
    assert output.command.type_url == "/test.counter.Reserve"
    assert output.cause == fx.seq(7)


def test_an_event_it_does_not_handle_is_answered_with_nothing(seen):
    # Unanswered, it would be sent again for good.
    parts = fx.policy_event_source("test.counter.Reserve", 0)
    (answer,) = fx.dispatch(fx.order_policy(seen), parts)
    assert (list(answer.outputs), answer.sequence) == ([], fx.seq(0))
    assert seen == []
