"""A policy's alarms, and the context it and a projector are handed.

Why it exists: an alarm is a message to the scheduler's own stream for the
target, whose id every language computes. Computed otherwise here, an alarm set
by a Rust policy is not found by a Python cancel. alarms.tsv is what angzarr's
Rust code sends (``AlarmOutputs`` and ``scheduler_of`` of angzarr-scheduler), so
no expected value is computed by the code under test.
"""

from __future__ import annotations

import csv
import pathlib
import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest

from angzarr import describe
from angzarr.proto.io.angzarr.component.v1 import policy_pb2
from angzarr.proto.io.angzarr.scheduler.v1 import scheduler_pb2
from angzarr.proto.io.angzarr.v1 import types_pb2
from angzarr.router import (
    CodedError,
    GrpcCode,
    PolicyContext,
    PolicyDispatch,
    ProjectionContext,
    ProjectorDispatch,
    StreamRoot,
    alarm,
    cancel_alarm,
    command,
    pack,
)

from . import contract as fx
from .gen import counter_pb2

INCREASED = "test.counter.Increased"
GAME = StreamRoot("game", uuid.UUID(int=7))
AT = datetime(2026, 12, 31, 12, tzinfo=UTC)
META = fx.full_meta("cmd-1", "corr-1", "pi_1234", "1.4.2", 1_700_000_000)

with (pathlib.Path(__file__).parent / "alarms.tsv").open(encoding="utf-8") as _file:
    EXAMPLES = list(csv.DictReader(_file, delimiter="\t"))


def _sent(*answered, meta=None) -> list[policy_pb2.Output]:
    """What a policy that answers ``answered`` sends for one event."""
    policy = PolicyDispatch("p").on_event("game", INCREASED, lambda _e, _c: answered)
    page = fx.event_page(7, pack(counter_pb2.Increased()))
    (answer,) = fx.dispatch(policy, fx.react_parts(GAME.cover(), [page]))
    return list(answer.outputs)


@pytest.mark.parametrize("row", EXAMPLES, ids=lambda r: f"{r['aggregate']}-{r['root']}")
def test_an_alarm_and_its_cancel_are_sent_as_rust_sends_them(row):
    target = StreamRoot(row["aggregate"], uuid.UUID(row["root"]))
    at = datetime.fromtimestamp(int(row["seconds"]), UTC)
    at += timedelta(microseconds=int(row["nanos"]) // 1000)
    sent = _sent(alarm(target, row["alarm"], at), cancel_alarm(target, row["alarm"]))
    for output, expected in zip(sent, ("alarm_output", "cancel_output"), strict=True):
        assert output.cover.aggregate == "scheduler"
        assert uuid.UUID(bytes=output.cover.root.value) == uuid.UUID(row["scheduler"])
        # The event that led to it, which the router names on every output.
        assert output.cause == fx.seq(7)
        output.ClearField("cause")
        assert output.SerializeToString(deterministic=True).hex() == row[expected]


def test_an_alarm_keeps_its_place_among_what_a_policy_sends():
    # The coordinator sends in order: a cancel after what it is to precede is
    # another meaning.
    reserve = command(GAME, counter_pb2.Reserve())
    sent = _sent(cancel_alarm(GAME, "turn"), reserve, alarm(GAME, "turn", AT))
    assert [output.command.type_url.rpartition(".")[2] for output in sent] == [
        "CancelAlarm",
        "Reserve",
        "ArmAlarm",
    ]


def test_an_alarm_in_another_zone_is_the_same_instant():
    away = AT.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert _sent(alarm(GAME, "turn", away)) == _sent(alarm(GAME, "turn", AT))


def test_an_alarm_at_a_time_without_a_zone_is_refused():
    # Taken for UTC, it would go off hours early or late, and nothing would say
    # so. Refused where the policy names it, so nothing of its answer is sent.
    with pytest.raises(CodedError) as refused:
        alarm(GAME, "turn", AT.replace(tzinfo=None))
    assert (refused.value.code, refused.value.grpc) == (
        "TIME_WITHOUT_ZONE",
        GrpcCode.INTERNAL,
    )
    assert refused.value.extras == {"time": "2026-12-31T12:00:00"}


def test_a_policy_that_sets_alarms_declares_them():
    policy = PolicyDispatch("p").on_event("game", INCREASED, lambda _e, _c: [])
    policy.sending("io.angzarr.scheduler.v1.ArmAlarm")
    described = describe(policy).policy
    assert list(described.sends) == [scheduler_pb2.ArmAlarm.DESCRIPTOR.full_name]
    # A command of the scheduler's, no fact that any aggregate may take.
    assert not described.shared_facts


@pytest.mark.parametrize(
    "root", [GAME, GAME.uuid, types_pb2.UUID(value=GAME.uuid.bytes)], ids=type
)
def test_an_output_takes_a_root_as_the_context_gives_it(root):
    (sent,) = _sent(command(root, counter_pb2.Reserve()))
    assert sent.cover == types_pb2.Cover(root=types_pb2.UUID(value=GAME.uuid.bytes))


def _seen_by(kind: str) -> object:
    """The context that a policy or a projector is handed for an event."""
    seen: list = []
    if kind == "policy":
        table = PolicyDispatch("p").on_event(
            "game", INCREASED, lambda _e, ctx: seen.append(ctx)
        )
    else:
        table = ProjectorDispatch("p", dict).on_event(
            INCREASED, lambda _p, _e, ctx: seen.append(ctx)
        )
    page = fx.event_page(7, pack(counter_pb2.Increased()))
    page.meta.CopyFrom(META)
    parts = {"policy": fx.react_parts, "projector": fx.project_parts}[kind]
    fx.dispatch(table, parts(GAME.cover(), [page]))
    (ctx,) = seen
    return ctx


COMMON = {
    "source_root": GAME,
    "recorded_at": datetime.fromtimestamp(1_700_000_000, UTC),
    "correlation_id": uuid.UUID(bytes=fx.root_of("corr-1")),
    "meta": META,
}


def test_a_policy_is_handed_no_sequence():
    # A sequence is control, not data: a policy that puts one in a message
    # makes business of it.
    ctx = _seen_by("policy")
    assert ctx == PolicyContext(**COMMON)
    assert not hasattr(ctx, "sequence")


def test_a_projector_is_handed_the_sequence_as_a_number():
    # It writes it beside its row, in one transaction, to take an event in once.
    assert _seen_by("projector") == ProjectionContext(**COMMON, sequence=7)


def test_a_root_is_shown_as_its_uuid():
    assert str(GAME) == "00000000-0000-0000-0000-000000000007"


def test_a_context_made_for_a_test_needs_nothing_but_what_the_test_is_about():
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    assert PolicyContext().recorded_at == epoch
    assert ProjectionContext(sequence=3).source_root == StreamRoot()
