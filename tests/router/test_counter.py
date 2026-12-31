"""What the router does around an aggregate's business code, over the
handler-contract tier's CounterAggregate: it folds the history it is given,
hands over the evidence of it, answers payloads alone, refuses typed and fails
coded. A router that did otherwise would have business code decide on another
state than the stream's.
"""

from __future__ import annotations

import pytest

from angzarr_client.router import CodedError, GrpcCode

from . import contract as fx
from .gen import counter_pb2


@pytest.fixture
def seen() -> list[fx.Observed]:
    return []


@pytest.fixture
def counter(seen):
    return fx.counter_aggregate(seen)


def _refused_error(counter, parts) -> CodedError:
    with pytest.raises(CodedError) as failed:
        fx.dispatch(counter, parts)
    return failed.value


@pytest.mark.parametrize("prior", [0, 1, 4])
def test_the_handler_sees_what_its_history_folds_to(counter, seen, prior):
    answer = fx.dispatch(counter, fx.increase_command(2, prior))
    assert seen == [fx.Observed(prior, prior > 0, prior)]
    # The answer is payloads alone: the coordinator numbers and stamps them.
    assert [fx.type_name(e) for e in answer.accepted.events] == [
        "test.counter.Increased"
    ] * 2
    state = counter_pb2.CounterState.FromString(answer.accepted.state.value)
    assert state.count == prior + 2


def test_a_starting_state_counts_as_history(counter, seen):
    # Folding from 0 instead would lose what the snapshot stands for.
    history = fx.starting_state_history(count=7, sequence=6, event_at=7)
    fx.dispatch(counter, [*history, *fx.increase_command(1)])
    assert seen == [fx.Observed(8, True, 8)]


def test_a_snapshot_alone_sets_the_next_sequence(counter, seen):
    # The stream's head is one past the snapshot where no event follows it.
    history = fx.starting_state_history(count=7, sequence=6, event_at=7)[:1]
    fx.dispatch(counter, [*history, *fx.increase_command(1)])
    assert seen == [fx.Observed(7, True, 7)]


@pytest.mark.parametrize("prefix", ["/", "type.googleapis.com/", "example.org/a/"])
def test_a_type_is_known_by_its_name_whatever_the_prefix(counter, seen, prefix):
    parts = fx.with_type_url_prefix(fx.increase_command(1, 2), prefix)
    answer = fx.dispatch(counter, parts)
    assert seen[-1].count == 2
    assert len(answer.accepted.events) == 1


def test_a_refusal_is_an_answer_and_typed(counter):
    answer = fx.dispatch(counter, fx.increase_command(0))
    typed = fx.refused_of(answer)
    assert fx.type_name(typed) == "test.counter.ValueNotPositive"
    assert fx.accepted_of(answer) is None


def test_an_unclassified_failure_names_no_cause(counter):
    err = _refused_error(counter, fx.failhard_command())
    assert err.code == "ANGZARR_REASON_UNHANDLED_HANDLER_ERROR"
    assert (err.grpc, err.extras) == (GrpcCode.INTERNAL, {})


def test_a_command_no_handler_takes_names_its_type(counter, seen):
    err = _refused_error(counter, fx.unhandled_command())
    assert err.code == "ANGZARR_REASON_UNKNOWN_COMMAND_TYPE"
    assert fx.type_name(_Url(err.extras["type_url"])) == "test.counter.Reserve"
    assert seen == []


class _Url:
    def __init__(self, type_url: str) -> None:
        self.type_url = type_url


def test_a_corrupt_event_fails_the_fold_and_is_its_cause(counter, seen):
    # Decided on without it, the state would be another than the stream's.
    parts = [*fx.corrupt_prior_history(), *fx.increase_command(1)]
    err = _refused_error(counter, parts)
    assert err.code == "ANGZARR_REASON_FOLD_FAILED"
    assert err.extras["cause"] == "ANGZARR_REASON_PAYLOAD_UNDECODABLE"
    assert err.extras["cause.kind"] == "event"
    assert err.extras["cause.message_type"] == "test.counter.Increased"
    assert seen == []


def test_a_corrupt_snapshot_is_undecodable_as_one(counter):
    parts = fx.starting_state_history(1, 0, 1)
    parts[0].snapshot.state.value = b"\xff\xff\xff"
    err = _refused_error(counter, [*parts, *fx.increase_command(1)])
    assert err.code == "ANGZARR_REASON_PAYLOAD_UNDECODABLE"
    assert err.grpc == GrpcCode.DATA_LOSS
    assert err.extras["kind"] == "snapshot"
