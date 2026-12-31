"""An author's function that hands back a coroutine, which the router does not
run.

Why it exists: calling an ``async def`` function runs nothing of it. An event
whose fold is one was answered as projected, its work never done, and no later
delivery would do it.
"""

from __future__ import annotations

import asyncio
import functools
import threading

import pytest

from angzarr_client.proto.io.angzarr.component.v1 import upcaster_pb2
from angzarr_client.router import (
    AggregateDispatch,
    CodedError,
    Emit,
    GrpcCode,
    PolicyDispatch,
    ProjectorDispatch,
    Rebuilder,
    UpcasterDispatch,
    pack,
)

from . import contract as fx
from .gen import counter_pb2

INCREASED = "test.counter.Increased"
KEY = "FUNCTION_ASYNC"
REFUSED = fx.refused_reserve(counter_pb2.ValueNotPositive())


async def coroutine(*_args):
    """What an author writes by mistake."""


async def generator(*_args):
    yield counter_pb2.Increased()


class Called:
    async def __call__(self, *_args):
        pass


def _aggregate(rebuilder=None) -> AggregateDispatch:
    return AggregateDispatch(
        "c", "counter", rebuilder or Rebuilder(counter_pb2.CounterState)
    )


def _projector() -> ProjectorDispatch:
    return ProjectorDispatch("p", dict).for_aggregates("counter")


# Each place that takes a function of the author's: how it is given.
PLACES = {
    "command": lambda fn: _aggregate().on_command("test.counter.IncreaseBy", fn),
    "fact": lambda fn: _aggregate().on_fact(INCREASED, fn),
    "state": lambda fn: _aggregate(Rebuilder(fn)),
    "apply": lambda fn: _aggregate(
        Rebuilder(counter_pb2.CounterState).apply(INCREASED, fn)
    ),
    "apply with context": lambda fn: _aggregate(
        Rebuilder(counter_pb2.CounterState).apply_with_context(INCREASED, fn)
    ),
    "policy": lambda fn: PolicyDispatch("p").on_event("counter", INCREASED, fn),
    "refused": lambda fn: PolicyDispatch("p").on_refused(fn),
    "projection": lambda fn: ProjectorDispatch("p", fn),
    "fold": lambda fn: _projector().on_event(INCREASED, fn),
    "finish": lambda fn: _projector().finish(fn),
    "rule": lambda fn: UpcasterDispatch("u", "counter").rule(INCREASED, "v2.I", fn),
}


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize(
    ("function", "name"),
    [
        (coroutine, "coroutine"),
        (generator, "generator"),
        (functools.partial(coroutine, 1), "coroutine"),
        (Called(), "Called"),
    ],
    ids=["coroutine", "generator", "partial", "object"],
)
def test_an_async_function_is_refused_where_it_is_given(place, function, name):
    with pytest.raises(CodedError) as refused:
        PLACES[place](function)
    assert (refused.value.code, refused.value.extras) == (
        KEY,
        {"function": f"{__name__}.{name}"},
    )


def hidden(*args):
    """A plain function to look at, whose answer is a coroutine."""
    return coroutine(*args)


def _increase(prior: int) -> list:
    return fx.increase_command(1, prior)


def _event() -> list:
    pages = fx.event_pages(counter_pb2.Increased(), range(1))
    return fx.react_parts(fx.cover_of("counter", "c-1"), pages)


def _upcast(table) -> None:
    page = fx.event_page(0, pack(counter_pb2.Increased()))
    table.answer(upcaster_pb2.UpcastRequest(event=page))


def _applying(table: AggregateDispatch) -> None:
    table.on_command("test.counter.IncreaseBy", lambda *_args: None)
    fx.dispatch(table, _increase(1))


# How each function given is reached by a call.
CALLS = {
    "command": lambda table: fx.dispatch(table, _increase(0)),
    "fact": lambda table: fx.dispatch(table, fx.ledger_fact("Increased", 0)),
    "state": _applying,
    "apply": _applying,
    "apply with context": _applying,
    "policy": lambda table: fx.dispatch(table, _event()),
    "refused": lambda table: table.handle_refusal(REFUSED),
    "projection": lambda table: fx.dispatch(table, fx.delivery("counter", 1)),
    "fold": lambda table: fx.dispatch(table, fx.delivery("counter", 1)),
    "finish": lambda table: fx.dispatch(table, fx.delivery("counter", 1)),
    "rule": _upcast,
}


def _defect(run) -> None:
    """``run`` fails as a defect, not to be tried again, that names what is
    async, itself or as the fold's cause."""
    with pytest.raises(CodedError) as failed:
        run()
    err = failed.value
    assert err.grpc == GrpcCode.INTERNAL
    named = f"{__name__}.hidden"
    assert (err.code, err.extras.get("function")) == (KEY, named) or (
        err.extras.get("cause"),
        err.extras.get("cause.function"),
    ) == (KEY, named)


@pytest.mark.filterwarnings("error")
@pytest.mark.parametrize("place", PLACES)
def test_a_coroutine_that_comes_back_is_a_defect(place):
    # A wrapped function looks like any other until it is called.
    _defect(lambda: CALLS[place](PLACES[place](hidden)))


def test_a_step_that_is_async_is_a_defect():
    # A step is given by an answer, not where the component is put together.
    table = _aggregate().on_command(
        "test.counter.IncreaseBy", lambda *_args: Emit([], hidden)
    )
    _defect(lambda: fx.dispatch(table, _increase(0)))


def test_a_function_that_runs_its_own_coroutine_to_its_end_is_answered():
    # What a generated projector's dispatch does: a plain function that hands
    # the coroutine to a loop of its own and waits for it.
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    projected = []

    async def project(event):
        projected.append(event.type_url)

    def fold(_projection, event, _ctx):
        return asyncio.run_coroutine_threadsafe(project(event), loop).result()

    try:
        table = _projector().on_event(INCREASED, fold)
        (answer,) = fx.dispatch(table, fx.delivery("counter", 1))
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join()
        loop.close()
    assert answer.sequence == fx.seq(0)
    assert projected == ["/test.counter.Increased"]
