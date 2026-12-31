"""An author's times: ``datetime`` in UTC and ``timedelta``.

Why it exists: Python takes a time without a zone for local time or for UTC,
depending on whom one asks, and protobuf takes it for UTC and says nothing. So
one is refused here. And what is finer than a microsecond is cut off, never
rounded: a time rounded up lies after the instant that it names.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone, tzinfo

import pytest
from google.protobuf.duration_pb2 import Duration
from google.protobuf.timestamp_pb2 import Timestamp

from angzarr.router import (
    AggregateDispatch,
    CodedError,
    CommandContext,
    Emit,
    GrpcCode,
    PageContext,
    Rebuilder,
    from_duration,
    from_timestamp,
    to_duration,
    to_timestamp,
)

from . import contract as fx
from .gen import counter_pb2

NOON = datetime(2026, 12, 31, 12, tzinfo=UTC)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
INCREASED = "test.counter.Increased"


class _NoOffset(tzinfo):
    """A zone that does not say its offset: no zone, for all its name."""

    def utcoffset(self, _moment):
        return None


@pytest.mark.parametrize(
    "moment",
    [NOON.replace(tzinfo=None), NOON.replace(tzinfo=_NoOffset())],
    ids=["none", "no offset"],
)
def test_a_time_without_a_zone_is_refused(moment):
    with pytest.raises(CodedError) as refused:
        to_timestamp(moment)
    err = refused.value
    assert (err.code, err.grpc) == ("TIME_WITHOUT_ZONE", GrpcCode.INTERNAL)
    assert err.extras == {"time": "2026-12-31T12:00:00"}


def test_a_time_in_any_zone_is_the_instant_it_names():
    away = datetime(2026, 12, 31, 17, 30, 0, 5, timezone(timedelta(hours=5.5)))
    sent = to_timestamp(away)
    assert (sent.ToJsonString(), sent.nanos) == ("2026-12-31T12:00:00.000005Z", 5000)
    assert from_timestamp(sent) == away
    assert from_timestamp(sent).tzinfo is UTC


@pytest.mark.parametrize("seconds", [0, -1])
def test_a_time_is_cut_to_the_microsecond_before_it(seconds):
    held = from_timestamp(Timestamp(seconds=seconds, nanos=1_999))
    assert held == EPOCH + timedelta(seconds=seconds, microseconds=1)


@pytest.mark.parametrize(
    ("span", "held"),
    [
        (timedelta(days=2, microseconds=3), Duration(seconds=172_800, nanos=3_000)),
        (timedelta(milliseconds=-1500), Duration(seconds=-1, nanos=-500_000_000)),
        (timedelta(0), Duration()),
    ],
    ids=str,
)
def test_a_span_is_the_same_both_ways(span, held):
    assert to_duration(span) == held
    assert from_duration(held) == span


@pytest.mark.parametrize(("nanos", "microseconds"), [(1_999, 1), (-1_999, -1)])
def test_a_span_is_cut_to_the_microsecond(nanos, microseconds):
    assert from_duration(Duration(nanos=nanos)) == timedelta(microseconds=microseconds)


def _applied(at: Timestamp | None) -> tuple[list, list]:
    """The contexts that a command's handler and the applier of the event it
    answers are handed, for a command accepted ``at``."""
    handled: list[CommandContext] = []
    applied: list[PageContext] = []

    def handle(_command, _state, ctx):
        handled.append(ctx)
        return Emit.of(counter_pb2.Increased())

    rebuilder = Rebuilder(counter_pb2.CounterState).apply_with_context(
        INCREASED, lambda _s, _e, ctx: applied.append(ctx)
    )
    table = AggregateDispatch("counter", "counter", rebuilder).on_command(
        "test.counter.IncreaseBy", handle
    )
    parts = fx.increase_command(1)
    if at is not None:
        parts[-1].command.recorded_at.CopyFrom(at)
    fx.dispatch(table, parts)
    return handled, applied


def test_an_aggregate_reads_when_its_input_was_accepted():
    at = Timestamp(seconds=1_700_000_000, nanos=123_456_789)
    (handled,), (applied,) = _applied(at)
    read = datetime.fromtimestamp(1_700_000_000, UTC) + timedelta(microseconds=123_456)
    assert (handled.recorded_at, applied.recorded_at) == (read, read)
    # On replay the event carries its whole time: so it does here.
    assert applied.meta.recorded_at == at


def test_what_carries_no_time_is_of_the_epoch():
    # A handler adds to it without asking first, as the Rust one does.
    (handled,), (applied,) = _applied(None)
    assert (handled.recorded_at, applied.recorded_at) == (EPOCH, EPOCH)
    assert not applied.meta.HasField("recorded_at")
    assert PageContext().recorded_at == CommandContext().recorded_at == EPOCH
