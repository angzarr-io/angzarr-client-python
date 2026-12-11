"""A property sweep over the router's fold and the counter's refusal
threshold, across a grid of (prior history, increase amount) the tier's
scenarios do not enumerate.

Why it exists: the reference model is the obvious one. The handler sees the
prior count at that next sequence and answers ``amount`` events, or the
typed refusal ValueNotPositive at amount 0. A divergence flags an
off-by-one in the fold or a wrong threshold.
"""

import pytest

from angzarr_client.router import Router

from . import contract as fx
from .gen import counter_pb2

_BOUND = 13  # 13 x 13 = 169 (prior, amount) combinations


@pytest.fixture
def seen() -> list[fx.Observed]:
    return []


@pytest.fixture
def bare_router(seen):
    r = Router()
    r.register_aggregate(fx.counter_aggregate(seen))
    yield r
    r.close()


def test_property_sweep(bare_router, seen):
    for prior_n in range(_BOUND):
        for amount in range(_BOUND):
            request = fx.increase_command(amount)
            prior = fx.prior_history(prior_n)
            if prior is not None:
                request.history.CopyFrom(prior)
            answer = bare_router.dispatch_handle(request)
            where = f"prior={prior_n} amount={amount}"
            if amount == 0:
                refused = fx.refused_of(answer)
                assert refused is not None, where
                assert refused.type_url == "/test.counter.ValueNotPositive", where
                continue
            assert len(answer.accepted.events) == amount, where
            state = counter_pb2.CounterState.FromString(answer.accepted.state.value)
            assert state.count == prior_n + amount, where
            assert seen[-1].count == prior_n, where
            assert seen[-1].next_sequence == prior_n, where
