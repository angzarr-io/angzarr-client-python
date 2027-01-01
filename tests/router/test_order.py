"""What the router does around a command's and a fact's business code, over the
handler-contract tier's order aggregate: what an answer holds, a decision made
in steps, and a refusal. Not stated by the tier, whose scenarios are those that
every router must word alike.

Why it exists: an answer is what the coordinator records. An event lost between
two steps, or a state without the last of them, would be recorded so for good.
"""

from __future__ import annotations

import pytest

from angzarr.router import (
    AggregateDispatch,
    CodedError,
    CommandContext,
    Emit,
    GrpcCode,
    NotIdempotent,
    Rebuilder,
    pack,
)

from . import contract as fx
from .gen import order_pb2

OUT_OF_STOCK = fx.Fails("refuses", item="apple", on_hand=0)


def _handled(behaviour, parts, seen=None):
    return fx.dispatch(
        fx.order_aggregate(behaviour, [] if seen is None else seen), parts
    )


def _added(item="apple", history=(), snapshot=None, **behaviour):
    parts = fx.order_command("AddItem", item, history, snapshot)
    return _handled(fx.OrderBehaviour(**behaviour), parts)


def _failure(**behaviour) -> CodedError:
    with pytest.raises(CodedError) as failed:
        _added(**behaviour)
    return failed.value


def _events(answer) -> list:
    """The answer's events, as their type's short name and first field."""
    first = {"ItemAdded": "item", "ItemDelivered": "item", "OrderNoteAdded": "note"}
    events = []
    for event in answer.accepted.events:
        name = fx.type_name(event).removeprefix("orders.v1.")
        message = getattr(order_pb2, name).FromString(event.value)
        events.append((name, getattr(message, first[name])))
    return events


def _state(answer) -> tuple:
    return fx.read_order_state(answer.accepted.state)


# --- what an answer holds --------------------------------------------------------


@pytest.mark.parametrize("version", ["1.4.2+build.7", ""])
def test_every_answer_reports_the_build_version(version):
    behaviour = fx.OrderBehaviour(program_version=version)
    accepted = _handled(behaviour, fx.order_command("AddItem", "apple"))
    recorded = _handled(behaviour, fx.order_fact("RecordItemDelivery", "apple"))
    refused = _added(program_version=version, fails=OUT_OF_STOCK)
    assert {accepted.program_version, recorded.program_version} == {version}
    assert (refused.program_version, refused.WhichOneof("answer")) == (
        version,
        "refused",
    )


def test_an_answer_holds_the_state_after_its_events():
    # The coordinator may store it as the snapshot: a state without the new
    # event would have the event lost to every later command.
    answer = _added(history=[("ItemAdded", "pear")])
    assert _state(answer) == (
        "/orders.v1.OrderState",
        [("apple", 1), ("pear", 1)],
        [],
        "",
    )


def test_a_command_answered_with_no_events_still_answers_its_state():
    parts = fx.order_command("Acknowledge", "", [("ItemAdded", "pear")])
    answer = _handled(fx.OrderBehaviour(), parts)
    assert _events(answer) == []
    assert _state(answer)[1] == [("pear", 1)]


def test_a_fact_answers_its_events_and_the_state_after_them():
    parts = fx.order_fact("RecordItemDelivery", "apple", [("ItemAdded", "apple")])
    answer = _handled(fx.OrderBehaviour(), parts)
    assert _events(answer) == [("ItemDelivered", "apple")]
    assert _state(answer)[2] == ["apple"]


def test_a_snapshot_of_an_older_build_is_decided_on():
    # Whether it may be used is the coordinator's to judge: the router's own
    # judgement would leave the state empty without a word.
    seen: list = []
    snapshot = fx.order_snapshot(["fig"], "1.0.0")
    parts = fx.order_command("AddItem", "apple", (), snapshot)
    _handled(fx.OrderBehaviour(program_version="2.0.0"), parts, seen)
    assert seen[0].items == ("fig",)


def test_an_aggregate_with_no_state_answers_none():
    # 14.170: a state that nobody declared would be stored as a snapshot.
    states: list = []

    def acknowledge(_command, state, _ctx):
        states.append(state)
        return Emit.of(order_pb2.ItemAdded(item="x"))

    bare = AggregateDispatch("order", "order", Rebuilder()).on_command(
        "orders.v1.Acknowledge", acknowledge
    )
    snapshot = fx.order_snapshot(["fig"], "")
    parts = fx.order_command("Acknowledge", "", [("ItemAdded", "pear")], snapshot)
    # The page follows the snapshot, which stands at sequence 0.
    parts[1].history.pages[0].sequence.sequence = 1
    answer = fx.dispatch(bare, parts)
    assert states == [None]
    assert not answer.accepted.HasField("state")
    assert len(answer.accepted.events) == 1


# --- a decision made in steps (decision 14.104) ----------------------------------


def test_a_step_sees_the_events_before_it_and_is_answered_with_them():
    answer = _added(returns="restock")
    assert _events(answer) == [
        ("ItemAdded", "apple"),
        ("OrderNoteAdded", "restock apple"),
    ]
    assert _state(answer) == (
        "/orders.v1.OrderState",
        [("apple", 1)],
        [],
        "restock apple",
    )


def test_steps_run_until_one_continues_nowhere():
    answer = _added(returns="chain", chain=30)
    notes = [("OrderNoteAdded", f"note {k}") for k in range(1, 31)]
    assert _events(answer) == [("ItemAdded", "apple"), *notes]


def test_a_facts_handler_may_take_steps_too():
    parts = fx.order_fact("RecordItemDelivery", "apple")
    answer = _handled(fx.OrderBehaviour(fact="delivered_note"), parts)
    assert _events(answer) == [
        ("ItemDelivered", "apple"),
        ("OrderNoteAdded", "delivered apple"),
    ]


def test_a_step_that_refuses_refuses_the_whole_command():
    # The events of the steps before it are not answered: nothing is recorded.
    answer = _added(returns="fails", step_fails=OUT_OF_STOCK)
    assert answer.refused == pack(order_pb2.ItemOutOfStock(item="apple"))
    assert fx.accepted_of(answer) is None


def test_a_step_that_fails_fails_the_whole_command():
    err = _failure(returns="fails", step_fails=fx.Fails("bug", code="LEDGER_OFFLINE"))
    assert err.extras == {"cause": "LEDGER_OFFLINE"}


# --- refusals (decisions 14.82, 14.121, 14.124) -----------------------------------


@pytest.mark.parametrize(
    ("fails", "typed"),
    [
        (OUT_OF_STOCK, order_pb2.ItemOutOfStock(item="apple")),
        (fx.Fails("price_moved", item="fig"), order_pb2.PriceMoved(item="fig")),
    ],
)
def test_a_refusal_is_answered_as_the_object_it_is(fails, typed):
    assert _added(fails=fails).refused == pack(typed)


def test_a_fact_that_refuses_is_a_bug_naming_the_refusal():
    # What a fact tells has happened: nothing may answer it with "no".
    behaviour = fx.OrderBehaviour(fact="fails", fact_fails=OUT_OF_STOCK)
    with pytest.raises(CodedError) as failed:
        _handled(behaviour, fx.order_fact("RecordItemDelivery", "apple"))
    assert failed.value.extras == {"cause": "orders.v1.ItemOutOfStock"}


def test_a_refusal_a_facts_handler_raises_itself_is_a_bug_too():
    def refuses(_fact, _state, _ctx):
        raise OUT_OF_STOCK.fail()

    order = AggregateDispatch("order", "order", Rebuilder()).on_fact(
        "orders.v1.RecordItemDelivery", refuses
    )
    with pytest.raises(CodedError) as failed:
        fx.dispatch(order, fx.order_fact("RecordItemDelivery", "apple"))
    assert failed.value.grpc == GrpcCode.INTERNAL
    assert failed.value.extras == {"cause": "orders.v1.ItemOutOfStock"}


# --- the step-idempotence helper ---------------------------------------------------


def _checked(step) -> None:
    order = fx.order_aggregate(fx.OrderBehaviour(), [])
    state = order_pb2.OrderState(items={"apple": 1})
    order.check_step_idempotent(state, CommandContext(), step)


def test_a_step_that_looks_at_the_state_is_idempotent():
    _checked(fx.restock_step("apple"))


def test_a_step_that_emits_again_is_named_with_what_it_emitted():
    with pytest.raises(NotIdempotent) as verdict:
        _checked(lambda _state, _ctx: Emit.of(fx.note("again")))
    assert [fx.type_name(e) for e in verdict.value.emitted] == [
        "orders.v1.OrderNoteAdded"
    ]
    assert verdict.value.failed is None
    assert not verdict.value.continued


def test_a_step_that_refuses_fails_the_check():
    def refuses(_state, _ctx):
        raise OUT_OF_STOCK.fail()

    with pytest.raises(NotIdempotent) as verdict:
        _checked(refuses)
    assert verdict.value.failed.extras == {"cause": "orders.v1.ItemOutOfStock"}
