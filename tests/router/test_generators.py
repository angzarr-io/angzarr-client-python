"""Handlers written as generators: business code that ``yield``s its answer
instead of returning a list.

Why it exists: nothing of a generator's body runs when it is called. Run after
the router has stopped watching the handler, its refusal is answered as a
crash, and tried again for good, and its other failures lose their keys.
"""

from __future__ import annotations

import pytest

from angzarr_client.proto.io.angzarr.v1 import types_pb2
from angzarr_client.router import (
    AggregateDispatch,
    Bug,
    CodedError,
    Emit,
    GrpcCode,
    PolicyDispatch,
    ProjectorDispatch,
    Rebuilder,
    Refused,
    UnclassifiedError,
    current_cover,
    fact,
)

from . import contract as fx
from .gen import counter_pb2

INCREASED = "test.counter.Increased"
UNHANDLED = "ANGZARR_REASON_UNHANDLED_HANDLER_ERROR"
PANICKED = {"cause": "ANGZARR_REASON_HANDLER_PANICKED"}
EVENT = counter_pb2.Increased()
OUTPUT = fact(None, EVENT)


def _yielding(error: Exception, first=EVENT):
    def handler(*_args):
        yield first
        raise error

    return handler


def _aggregate(handler) -> AggregateDispatch:
    return (
        AggregateDispatch("c", "counter", Rebuilder(counter_pb2.CounterState))
        .on_command("test.counter.IncreaseBy", handler)
        .on_fact(INCREASED, handler)
    )


def _policy(event: str, handler) -> PolicyDispatch:
    return PolicyDispatch("p").on_event("counter", event, handler)


def _projector(finisher) -> ProjectorDispatch:
    return ProjectorDispatch("p", dict).for_aggregates("counter").finish(finisher)


def _failure(target, parts) -> tuple:
    with pytest.raises(CodedError) as failed:
        fx.dispatch(target, parts)
    return failed.value.code, failed.value.grpc, failed.value.extras


def _fact_parts() -> list:
    return fx.ledger_fact("Increased", 0)


def _event_parts(event) -> list:
    pages = fx.event_pages(event, range(1))
    return fx.react_parts(fx.cover_of("counter", "c-1"), pages)


@pytest.mark.parametrize("step", [False, True], ids=["handler", "step"])
def test_a_command_refused_after_a_yield_is_refused(step):
    refusing = _yielding(Refused(counter_pb2.ValueNotPositive()))
    first = (lambda *_args: Emit([], refusing)) if step else refusing
    answer = fx.dispatch(_aggregate(first), fx.increase_command(1))
    assert answer.refused.type_url == "/test.counter.ValueNotPositive"


# What escapes, and what it is answered as, whatever the handler's shape.
FAILURES = [
    (UnclassifiedError("x"), (UNHANDLED, GrpcCode.INTERNAL, {})),
    (Bug("SEAT", n=1), (UNHANDLED, GrpcCode.INTERNAL, {"cause": "SEAT", "cause.n": "1"})),
    (ValueError("x"), (UNHANDLED, GrpcCode.UNAVAILABLE, PANICKED)),
    (
        Refused(counter_pb2.ValueNotPositive()),
        (UNHANDLED, GrpcCode.INTERNAL, {"cause": "test.counter.ValueNotPositive"}),
    ),
]  # fmt: skip


@pytest.mark.parametrize(("error", "answered"), FAILURES)
@pytest.mark.parametrize("kind", ["fact", "policy", "projector"])
def test_a_failure_after_a_yield_is_answered_as_any(kind, error, answered):
    handler = _yielding(error)
    reacting = _yielding(error, OUTPUT)
    target, parts = {
        "fact": lambda: (_aggregate(handler), _fact_parts()),
        "policy": lambda: (
            _policy(INCREASED, reacting),
            _event_parts(counter_pb2.Increased()),
        ),
        "projector": lambda: (_projector(handler), fx.delivery("counter", 1)),
    }[kind]()
    assert _failure(target, parts) == answered


@pytest.mark.parametrize("event", ["StreamDeleted", "StreamEnded"])
def test_an_answer_not_written_yet_says_so_from_a_generator(event):
    # A crash says that the handler is broken; this one is only unwritten.
    policy = _policy(f"io.angzarr.v1.{event}", _yielding(NotImplementedError(), OUTPUT))
    parts = _event_parts(getattr(types_pb2, event)())
    if event == "StreamEnded":
        parts[-1].event.ClearField("event")
        parts[-1].event.meta_event.ended.SetInParent()
    assert _failure(policy, parts)[0] == "ANSWER_UNWRITTEN"


def test_a_generator_reads_its_event_and_answers_all_it_yields():
    seen = []

    def react(_event, _ctx):
        for _ in range(2):
            seen.append(current_cover().aggregate)
            yield OUTPUT

    (answer,) = fx.dispatch(
        _policy(INCREASED, react), _event_parts(counter_pb2.Increased())
    )
    assert (len(answer.outputs), seen) == (2, ["counter"] * 2)


def test_an_answer_that_is_no_message_is_the_handlers_crash():
    # Packed outside the handler's own call it would be the router's.
    aggregate = _aggregate(lambda *_args: [1])
    crashed = (UNHANDLED, GrpcCode.UNAVAILABLE, PANICKED)
    assert _failure(aggregate, fx.increase_command(1)) == crashed
