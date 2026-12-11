"""Concurrent dispatch: parallel dispatches from several threads against
one router stay isolated.

Why it exists: the host runs dispatch on a worker pool, and the router keeps
no state between deliveries. So the state a handler sees must reflect only
its own delivery's history, never another thread's.
"""

from concurrent.futures import ThreadPoolExecutor

from angzarr_client.router import AggregateDispatch, Emit, Rebuilder, Router

from . import contract as fx
from .gen import counter_pb2

_THREADS = 8
_ITERATIONS = 50


def _echo_count(_cmd, state, _ctx):
    """Answer one event carrying the count the handler saw."""
    return Emit.of(counter_pb2.CounterState(count=state.count))


def _count_increases(state, _event):
    state.count += 1


def test_concurrent_dispatches_isolate_state():
    router = Router()
    router.register_aggregate(
        AggregateDispatch(
            "counter",
            "counter",
            Rebuilder(factory=counter_pb2.CounterState).apply(
                fx.fq(counter_pb2.Increased), _count_increases
            ),
        ).on_command(fx.fq(counter_pb2.IncreaseBy), _echo_count)
    )

    def counts_seen(prior_n: int) -> list[int]:
        """The count the handler saw on each of this thread's dispatches,
        every one over a history of ``prior_n`` increases."""
        prior = fx.prior_history(prior_n)
        seen = []
        for _ in range(_ITERATIONS):
            request = fx.increase_command(1)
            if prior is not None:
                request.history.CopyFrom(prior)
            answer = router.dispatch_handle(request)
            event = answer.accepted.events[0]
            seen.append(counter_pb2.CounterState.FromString(event.value).count)
        return seen

    try:
        # A worker's exception is re-raised here, by its future's result().
        with ThreadPoolExecutor(max_workers=_THREADS) as pool:
            futures = {n: pool.submit(counts_seen, n) for n in range(_THREADS)}
            seen = {n: future.result() for n, future in futures.items()}
    finally:
        router.close()

    assert seen == {n: [n] * _ITERATIONS for n in range(_THREADS)}
