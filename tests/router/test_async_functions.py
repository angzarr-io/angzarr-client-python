"""An author's ``async def`` functions: a projector's and a reactor's are run to
their end, on one loop that they share; anyone else's is refused.

Why it exists: calling an ``async def`` function runs nothing of it. An event
whose fold is one was answered as projected, its work never done, and no later
delivery would do it. And one that is run must end as a plain one does, however
it ends: its call is answered, and the loop serves the next.
"""

from __future__ import annotations

import asyncio
import functools
import threading
from collections.abc import Awaitable
from types import NoneType
from typing import get_args

import grpc
import pytest

from angzarr import ComponentHost, describe
from angzarr.proto.io.angzarr.component.v1 import reactor_pb2, upcaster_pb2
from angzarr.proto.io.angzarr.v1 import types_pb2
from angzarr.router import (
    AggregateDispatch,
    Bug,
    CodedError,
    Deliver,
    Emit,
    GrpcCode,
    PolicyDispatch,
    ProjectorDispatch,
    ReactorDispatch,
    Rebuilder,
    Router,
    Skip,
    UpcasterDispatch,
    command,
    current_page,
    pack,
)
from angzarr.router.projector import Fold
from angzarr.router.reactor import Verdict

from . import contract as fx
from .gen import counter_pb2
from .test_host import started  # noqa: F401 - the fixture

INCREASED = "test.counter.Increased"
KEY = "FUNCTION_ASYNC"
REFUSED = fx.refused_reserve(counter_pb2.ValueNotPositive())
BOOK = types_pb2.EventBook(
    cover=fx.cover_of("counter", "c-1"),
    pages=fx.event_pages(counter_pb2.Increased(), [0]),
)
TRIGGER = reactor_pb2.ReactorTrigger(trigger=BOOK, key=fx.uuid_of("key"))
REFUSAL = reactor_pb2.ReactorRefusal(
    refusal=types_pb2.RefusedCommand(trigger=BOOK), key=fx.uuid_of("key")
)


async def coroutine(*_args):
    """What an author writes by mistake."""


async def generator(*_args):
    yield counter_pb2.Increased()


async def _deliver(*_args):
    return Deliver()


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
    table.answer(upcaster_pb2.UpcastRequest(events=types_pb2.EventBook(pages=[page])))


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


def _reactor(act=lambda *_args: None, verdict=_deliver) -> ReactorDispatch:
    return ReactorDispatch("r").on_event("counter", INCREASED, act, verdict)


def _project(table):
    (answer,) = fx.dispatch(table, fx.delivery("counter", 1))
    return answer


# Each function of a projector and a reactor: given, and reached by a call.
ACTING = {
    "fold": lambda fn: _project(_projector().on_event(INCREASED, fn)),
    "finish": lambda fn: _project(_projector().finish(fn)),
    "act": lambda fn: _reactor(fn).react(TRIGGER),
    "verdict": lambda fn: _reactor(verdict=fn).verdict(
        reactor_pb2.VerdictRequest(trigger=TRIGGER)
    ),
    "refusal": lambda fn: _reactor().on_refused(fn, _deliver).handle_refusal(REFUSAL),
    "verdict on a refusal": lambda fn: _reactor()
    .on_refused(coroutine, fn)
    .verdict(reactor_pb2.VerdictRequest(refusal=REFUSAL)),
}


@pytest.mark.parametrize("wrapped", [False, True], ids=["async", "hidden"])
@pytest.mark.parametrize("place", ACTING)
def test_an_async_function_that_acts_is_run_to_its_end(place, wrapped):
    done: list = []

    async def work(*args):
        await asyncio.sleep(0)
        # What it is told of the event is there on the loop as well.
        done.append(current_page().cover.aggregate)
        return Deliver() if place.startswith("verdict") else None

    ACTING[place]((lambda *args: work(*args)) if wrapped else work)
    assert done == ["counter"]


@pytest.mark.parametrize("place", ["finish", "act"])
def test_what_an_async_function_answers_is_sent(place):
    sent = counter_pb2.Reserve()

    async def work(*_args):
        return [command(None, sent)] if place == "act" else [sent]

    answer = ACTING[place](work)
    if place == "act":
        assert answer.outputs[0].command == pack(sent)
    else:
        assert list(answer.publish) == [pack(sent)]


@pytest.mark.parametrize("place", ACTING)
def test_an_async_function_that_yields_is_refused(place):
    # Nothing would run it through.
    with pytest.raises(CodedError) as refused:
        ACTING[place](generator)
    assert (refused.value.code, refused.value.extras) == (
        KEY,
        {"function": f"{__name__}.generator"},
    )


@pytest.mark.parametrize("place", ACTING)
def test_a_defect_of_an_async_function_is_named_as_a_plain_ones(place):
    async def fails(*_args):
        raise Bug("book-lost")

    with pytest.raises(CodedError) as failed:
        ACTING[place](fails)
    assert "book-lost" in failed.value.extras.values()
    assert failed.value.grpc == GrpcCode.INTERNAL


@pytest.mark.parametrize(
    "escape", [SystemExit, KeyboardInterrupt, asyncio.CancelledError, KeyError]
)
def test_a_crash_of_an_async_function_is_answered_and_the_next_is_served(
    started, escape  # noqa: F811
):
    # Let through, an exit ends the loop's thread: this call and every later
    # one of an async function would be waited for for good.
    escapes = [escape]

    async def fold(*_args):
        if escapes:
            raise escapes.pop()

    table = _projector().on_event(INCREASED, fold)
    channel = started(ComponentHost(Router()).add_projector(table, describe(table)))
    with pytest.raises(grpc.RpcError) as failed:
        fx.send(channel, fx.delivery("counter", 1))
    assert failed.value.code() == grpc.StatusCode.UNAVAILABLE
    (answer,) = fx.send(channel, fx.delivery("counter", 1))
    assert answer.sequence == fx.seq(0)


def _leave(ends):
    raise ends


async def _ends(ends):
    raise ends


async def _gathers(ends):
    await asyncio.gather(_ends(ends), asyncio.sleep(0))


async def _groups(ends):
    async with asyncio.TaskGroup() as group:
        group.create_task(_ends(ends))


async def _forgets(ends):
    task = asyncio.create_task(_ends(ends))
    # The loop has gone round, and the task has run, once this goes on.
    await asyncio.sleep(0)
    assert task.done()


async def _calls_soon(ends):
    asyncio.get_running_loop().call_soon(_leave, ends)
    await asyncio.sleep(0)


async def _stops(_ends):
    asyncio.get_running_loop().stop()
    await asyncio.sleep(0)


@pytest.mark.parametrize("ends", [SystemExit, KeyboardInterrupt])
@pytest.mark.parametrize(
    ("way", "crashes"),
    [
        (_gathers, True),
        (_groups, True),
        (_forgets, False),
        (_calls_soon, False),
        (_stops, False),
    ],
    ids=["gather", "group", "forgotten task", "call soon", "stop"],
)
def test_nothing_that_an_async_function_starts_ends_the_loop(
    started, way, crashes, ends  # noqa: F811
):
    # The loop is everyone's: once it ends, this call, the one that waits beside
    # it and every later one are waited for for good, and the host says SERVING.
    release = asyncio.Event()
    waiting = threading.Event()

    async def fold(_projection, _event, ctx):
        root = ctx.source_root.uuid.bytes
        if root == fx.root_of("beside"):
            waiting.set()
            await release.wait()
        elif root == fx.root_of("ends"):
            await way(ends())
        else:
            release.set()

    table = _projector().on_event(INCREASED, fold)
    channel = started(ComponentHost(Router()).add_projector(table, describe(table)))
    held = fx.tracked_book("beside", [0])
    beside = fx.rpc(channel, held)(iter(held), timeout=20)
    assert waiting.wait(20)
    if crashes:
        with pytest.raises(grpc.RpcError) as failed:
            fx.send(channel, fx.tracked_book("ends", [0]))
        assert failed.value.code() == grpc.StatusCode.UNAVAILABLE
    else:
        assert len(fx.send(channel, fx.tracked_book("ends", [0]))) == 1
    assert len(fx.send(channel, fx.tracked_book("next", [0]))) == 1
    assert len(list(beside)) == 1


def test_async_functions_share_one_loop_and_wait_side_by_side(started):  # noqa: F811
    # The first waits for what only the second does, and by a thing that is of
    # one loop: on two loops, or one after the other, it never ends.
    first = asyncio.Event()
    waiting = threading.Event()

    async def fold(_projection, _event, ctx):
        if ctx.source_root.uuid.bytes == fx.root_of("first"):
            waiting.set()
            await first.wait()
        else:
            first.set()

    table = _projector().on_event(INCREASED, fold)
    channel = started(ComponentHost(Router()).add_projector(table, describe(table)))
    held = fx.tracked_book("first", [0])
    call = fx.rpc(channel, held)(iter(held), timeout=20)
    assert waiting.wait(20)
    fx.send(channel, fx.tracked_book("second", [0]))
    assert len(list(call)) == 1


def test_a_function_that_runs_its_own_coroutine_to_its_end_is_answered():
    # A plain function that hands the coroutine to a loop of its own and waits
    # for it.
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


def _answers(shape) -> set:
    """What a function of ``shape``, a type of the package, may answer."""
    return set(get_args(get_args(shape)[-1]))


def test_the_types_of_functions_that_may_be_async_say_so():
    """Why: the package carries its types (``py.typed``). A type that has only the
    plain answer makes a checker reject the ``async`` function that is run here."""
    assert _answers(Fold) == {NoneType, Awaitable[None]}
    assert _answers(Verdict) == {Deliver, Skip, Awaitable[Deliver | Skip]}
