"""Binds the handler-contract tier's ``compensation.feature`` (decision
14.74) to this package's process-manager compensation tooling
(``angzarr_client.Compensation``), as angzarr-embedded-conformance's
``compensation.test.rs`` binds it to the markup's.

Why it exists: an author pairs each step with its undo once, and the tooling
builds every rollback from React or ReactToRefusal alike: the failed event,
then each completed step's undo as a fact output, newest first. A step that
completes after the rollback is undone at once. An undo that targets a
command is refused at registration (decision 14.83). The shipment's React
and ReactToRefusal are written here as an author writes them.
"""

from __future__ import annotations

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from angzarr_client import Compensation, UndoTargetsCommand
from angzarr_client.router import Reaction, fact

from . import contract as fx
from .gen import compensation_pb2 as c

scenarios(str(fx.FIXTURE.parent / "compensation.feature"))

INVENTORY = fx.uuid_of("inventory-1")
PAYMENT = fx.uuid_of("payment-1")


def _steps(restocks: bool) -> Compensation:
    """The shipment's steps, in order, "reserve stock"'s undo sending
    RestockItems (a command) where ``restocks``, else ReleaseStock (a
    fact); raises UndoTargetsCommand for a command."""
    reserve_undoes = c.RestockItems if restocks else c.ReleaseStock
    return (
        Compensation(
            failed=lambda _state, reason: c.ShipmentFailed(reason=reason),
            rolled_back=lambda state: state.failed,
        )
        .step(
            "reserve stock",
            completed_by=c.ReservationRecorded,
            undoes=reserve_undoes,
            recorded=lambda state: (
                c.ReservationRecorded(reservation_id=state.reservation_id)
                if state.reservation_id
                else None
            ),
            undo=lambda done: fact(
                INVENTORY, reserve_undoes(reservation_id=done.reservation_id)
            ),
        )
        .step(
            "charge payment",
            completed_by=c.ChargeRecorded,
            undoes=c.RefundPayment,
            recorded=lambda state: (
                c.ChargeRecorded(charge_id=state.charge_id) if state.charge_id else None
            ),
            undo=lambda done: fact(PAYMENT, c.RefundPayment(charge_id=done.charge_id)),
        )
    )


class Shipment:
    """One scenario: the shipment's state, which undo "reserve stock"
    sends, its steps' registration, and the call that answered with what."""

    def __init__(self) -> None:
        self.state = c.ShipmentState()
        self.restocks = False
        self._registered: Compensation | UndoTargetsCommand | None = None
        self.answered: tuple[str, Reaction] | None = None

    def registration(self) -> Compensation | UndoTargetsCommand:
        """The steps' registration, on first use (the shipment starting)."""
        if self._registered is None:
            try:
                self._registered = _steps(self.restocks)
            except UndoTargetsCommand as refused:
                self._registered = refused
        return self._registered

    def compensation(self) -> Compensation:
        registered = self.registration()
        assert isinstance(registered, Compensation), f"refused: {registered}"
        return registered

    def complete(self, name: str) -> None:
        if name == "reserve stock":
            self.state.reservation_id = "r1"
        elif name == "charge payment":
            self.state.charge_id = "c1"
        else:
            raise AssertionError(f"no step {name!r}")

    def react(self, handed) -> None:
        """The shipment's React, as its author writes it: a step's
        completion recorded, or the work that cannot finish rolled back."""
        compensation = self.compensation()
        if isinstance(handed, c.StockReserved):
            recorded = c.ReservationRecorded(reservation_id=handed.reservation_id)
            answer = compensation.reply(self.state, recorded)
        elif isinstance(handed, c.PaymentCharged):
            recorded = c.ChargeRecorded(charge_id=handed.charge_id)
            answer = compensation.reply(self.state, recorded)
        else:
            answer = compensation.rollback(self.state, "address undeliverable")
        self.answered = ("React", answer)

    def react_to_refusal(self, refusal) -> None:
        """The shipment's ReactToRefusal: a refused step rolls it back."""
        reason = (
            "out of stock" if isinstance(refusal, c.OutOfStock) else "payment declined"
        )
        self.answered = (
            "ReactToRefusal",
            self.compensation().rollback(self.state, reason),
        )

    def answer(self, call: str | None = None) -> Reaction:
        assert self.answered is not None, "answered"
        answered, answer = self.answered
        if call is not None:
            assert answered == call, f"answered by {answered}, not {call}"
        return answer


@pytest.fixture
def shipment() -> Shipment:
    return Shipment()


def _named(event) -> str:
    """An event as the feature names it."""
    name = type(event).__name__
    return f'{name} "{event.reason}"' if isinstance(event, c.ShipmentFailed) else name


def _sent(answer: Reaction) -> list[str]:
    """The facts an answer sends, by type name; each must be a fact."""
    for output in answer.outputs:
        assert output.WhichOneof("body") == "fact", f"an undo is a fact: {output}"
    return [fx.type_name(output.fact).rsplit(".", 1)[-1] for output in answer.outputs]


@given("the shipment process manager's steps, registered at startup")
def _registered(shipment):
    pass


@given(
    parsers.re(
        r'"reserve stock" is registered with an undo that sends "(?P<target>[^"]+)"'
    )
)
def _undo_sends(shipment, target):
    shipment.restocks = {
        "test.compensation.RestockItems": True,
        "test.compensation.ReleaseStock": False,
    }[target]


@given(
    parsers.re(
        r"the shipment has (?:completed no step and )?sent (?:ReserveStock|ChargePayment)"
    )
)
def _sent_only(shipment):
    # A command sent and not yet answered completes no step.
    pass


@given(
    parsers.re(
        r'the shipment has completed "(?P<first>[^"]+)"(?: and "(?P<second>[^"]+)")?'
    )
)
def _completed(shipment, first, second):
    shipment.complete(first)
    if second:
        shipment.complete(second)


@given(
    parsers.re(r'the shipment has completed "(?P<done>[^"]+)" and sent ChargePayment')
)
def _completed_and_sent(shipment, done):
    shipment.complete(done)


@given(
    parsers.re(
        r'the shipment has completed "(?P<done>[^"]+)", sent ChargePayment, and rolled back'
    )
)
def _rolled_back(shipment, done):
    shipment.complete(done)
    shipment.state.failed = True


@when("the inventory's StockReserved event is handed to the shipment")
def _stock_reserved(shipment):
    shipment.react(c.StockReserved(reservation_id="r1"))


@when("the payment aggregate's PaymentCharged event is handed to the shipment")
def _payment_charged(shipment):
    shipment.react(c.PaymentCharged(charge_id="c1"))


@when("the shipping aggregate's AddressUndeliverable event is handed to the shipment")
def _undeliverable(shipment):
    shipment.react(c.AddressUndeliverable())


@when("the payment aggregate refuses ChargePayment with PaymentDeclined")
def _declined(shipment):
    shipment.react_to_refusal(c.PaymentDeclined())


@when("the inventory refuses ReserveStock with OutOfStock")
def _out_of_stock(shipment):
    shipment.react_to_refusal(c.OutOfStock())


@when("the shipment process manager starts")
def _starts(shipment):
    shipment.registration()


@then(parsers.re(r"it records (?P<event>\w+) alone, and sends nothing"))
def _records_alone(shipment, event):
    answer = shipment.answer("React")
    assert [_named(e) for e in answer.events] == [event]
    assert answer.outputs == []


@then(parsers.re(r'its answer records ShipmentFailed "(?P<reason>[^"]+)"'))
def _react_failed(shipment, reason):
    assert [_named(e) for e in shipment.answer("React").events] == [
        f'ShipmentFailed "{reason}"'
    ]


@then(
    parsers.re(
        r"its answer sends the facts (?P<listed>.+), in one write with ShipmentFailed"
    )
)
def _react_sends(shipment, listed):
    answer = shipment.answer("React")
    assert [type(e) for e in answer.events] == [c.ShipmentFailed]
    assert _sent(answer) == listed.split(" then ")


@then(
    parsers.re(
        r'the shipment\'s ReactToRefusal answer records ShipmentFailed "(?P<reason>[^"]+)"(?P<alone> alone, and sends nothing)?'
    )
)
def _refusal_failed(shipment, reason, alone):
    answer = shipment.answer("ReactToRefusal")
    assert [_named(e) for e in answer.events] == [f'ShipmentFailed "{reason}"']
    if alone:
        assert answer.outputs == []


@then(parsers.re(r"it sends the fact (?P<name>\w+) alone"))
def _sends_alone(shipment, name):
    assert _sent(shipment.answer()) == [name]


@then(parsers.re(r"it records (?P<event>\w+) and sends the fact (?P<name>\w+) at once"))
def _records_and_undoes(shipment, event, name):
    answer = shipment.answer("React")
    assert [_named(e) for e in answer.events] == [event]
    assert _sent(answer) == [name]


@then("registration succeeds")
def _registration_succeeds(shipment):
    shipment.compensation()


@then(
    parsers.re(
        r'registration is refused, naming the step "(?P<name>[^"]+)" and its undo\'s target, the command "(?P<command>[^"]+)"'
    )
)
def _registration_refused(shipment, name, command):
    refused = shipment.registration()
    assert isinstance(refused, UndoTargetsCommand), f"registered: {refused}"
    assert (refused.step, refused.command) == (name, command)
