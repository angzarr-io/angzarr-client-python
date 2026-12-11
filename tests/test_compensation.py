"""The compensation tooling's edges (angzarr_client.compensation, decision
14.74), beside the handler-contract tier's compensation.feature
(tests/router/test_handler_contract.py), as angzarr-embedded's
compensation.test.rs has them.

Why these tests exist: the feature pins the shipment's two steps; these pin
what it does not reach. A reply of no step's is recorded alone. The failed
event is built from the state as well as the reason. The answer is the
router's own Reaction, so a PM handler returns it as it is. And a refused
registration is a code and its args, never English.
"""

from __future__ import annotations

import pytest

from angzarr_client import Compensation, UndoTargetsCommand
from angzarr_client.error_codes import codes
from angzarr_client.router import Reaction
from tests.router.gen import compensation_pb2 as c


def order() -> Compensation:
    """Two steps: "reserve", undone by a fact (ReleaseStock), and "charge",
    undone by a fact (RefundPayment). Outputs are plain labels here: the
    tooling passes through what ``undo`` builds."""
    return (
        Compensation(
            # Built from the state too: the PM's events carry its data.
            failed=lambda state, reason: ("failed", reason, state.charge_id),
            rolled_back=lambda state: state.failed,
        )
        .step(
            "reserve",
            completed_by=c.ReservationRecorded,
            undoes=c.ReleaseStock,
            recorded=lambda s: c.ReservationRecorded() if s.reservation_id else None,
            undo=lambda _: "release",
        )
        .step(
            "charge",
            completed_by=c.ChargeRecorded,
            undoes=c.RefundPayment,
            recorded=lambda s: c.ChargeRecorded() if s.charge_id else None,
            undo=lambda _: "refund",
        )
    )


def test_a_rollback_answers_the_failure_and_the_recorded_undos_newest_first():
    both = c.ShipmentState(reservation_id="r", charge_id="c")
    assert order().rollback(both, "no") == Reaction(
        events=[("failed", "no", "c")], outputs=["refund", "release"]
    )
    charged = c.ShipmentState(charge_id="c")
    assert order().rollback(charged, "no") == Reaction(
        events=[("failed", "no", "c")], outputs=["refund"]
    )


def test_a_reply_is_undone_only_once_rolled_back_and_only_for_its_step():
    charged = c.ChargeRecorded(charge_id="c")
    assert order().reply(c.ShipmentState(), charged) == Reaction(events=[charged])
    failed = c.ShipmentState(failed=True)
    assert order().reply(failed, charged) == Reaction(
        events=[charged], outputs=["refund"]
    )
    reserved = c.ReservationRecorded()
    assert order().reply(failed, reserved) == Reaction(
        events=[reserved], outputs=["release"]
    )
    # No step is recorded by it: the reply alone.
    unrelated = c.AddressUndeliverable()
    assert order().reply(failed, unrelated) == Reaction(events=[unrelated])


def test_an_undo_to_a_message_no_command_entry_declares_is_registered():
    # ShipmentFailed has no (command) entry: nothing declares it refusable.
    order().step(
        "lone",
        completed_by=c.AddressUndeliverable,
        undoes=c.ShipmentFailed.DESCRIPTOR,
        recorded=lambda s: None,
        undo=lambda _: None,
    )


def test_the_refusal_is_a_code_and_its_args_never_english():
    with pytest.raises(UndoTargetsCommand) as refused:
        order().step(
            "ship",
            completed_by=c.AddressUndeliverable,
            undoes=c.RestockItems,
            recorded=lambda s: None,
            undo=lambda _: None,
        )
    assert refused.value.code == codes.UNDO_TARGETS_COMMAND == "UNDO_TARGETS_COMMAND"
    assert refused.value.details == {
        "step": "ship",
        "command": "test.compensation.RestockItems",
    }
    assert (
        str(refused.value)
        == "UNDO_TARGETS_COMMAND step=ship command=test.compensation.RestockItems"
    )
