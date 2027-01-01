"""What the router refuses before it calls business code: a call whose parts do
not make a whole one, an edition, an input that names another stream, a payload
in a format this package cannot read, and the end or the delete of a stream that
nobody wrote an answer for.

Why it exists: business code cannot tell any of these from the ordinary case. A
trial would be booked as real, a command decided on half of its history, a
deleted customer kept on a list for good.
"""

from __future__ import annotations

import pytest

from angzarr import compute_root
from angzarr.proto.io.angzarr.component.v1 import (
    command_handler_pb2 as handler_pb2,
)
from angzarr.proto.io.angzarr.component.v1 import policy_pb2
from angzarr.proto.io.angzarr.v1 import types_pb2
from angzarr.router import (
    AggregateDispatch,
    CodedError,
    Emit,
    GrpcCode,
    HandleCall,
    PolicyDispatch,
    ProjectorDispatch,
    Rebuilder,
    RecordCall,
    current_page,
    end_stream,
    pack,
)

from .. import marked
from . import contract as fx
from .gen import counter_pb2, order_pb2

INCREASED = "test.counter.Increased"
DELETED = "io.angzarr.v1.StreamDeleted"
ENDED = "io.angzarr.v1.StreamEnded"
ORDER = compute_root("shop", "order-1")


def _failure(run, *args) -> CodedError:
    with pytest.raises(CodedError) as failed:
        run(*args)
    return failed.value


# --- the parts of a call ------------------------------------------------------------


def _book(*sequences: int) -> types_pb2.EventBook:
    event = pack(counter_pb2.Increased())
    pages = [fx.event_page(sequence, event) for sequence in sequences]
    return fx.event_book(COMMAND.command.command.cover, pages)


def _part(*sequences: int) -> handler_pb2.HandleRequest:
    return handler_pb2.HandleRequest(history=_book(*sequences))


def _window(*sequences: int) -> handler_pb2.HandleRequest:
    return handler_pb2.HandleRequest(window=_book(*sequences))


def _of_another_stream(part: handler_pb2.HandleRequest) -> handler_pb2.HandleRequest:
    book = part.history if part.HasField("history") else part.window
    book.cover.root.value = bytes(16)
    return part


def _snapshot(sequence: int) -> handler_pb2.HandleRequest:
    snapshot = types_pb2.Snapshot(sequence=fx.seq(sequence))
    return handler_pb2.HandleRequest(snapshot=snapshot)


(COMMAND,) = fx.increase_command(1)


@pytest.mark.parametrize(
    "parts",
    [
        [],
        [_part(0)],
        [COMMAND, COMMAND],
        [COMMAND, _part(0)],
        [_snapshot(1), _snapshot(2), COMMAND],
        [_part(0), _snapshot(1), COMMAND],
        [_part(1), _part(1), COMMAND],
        [_part(2), _part(1), COMMAND],
        [_part(2, 1), COMMAND],
        [_snapshot(3), _part(3), COMMAND],
        [_window(1), _part(2), COMMAND],
        [_window(2), _window(1), COMMAND],
        [handler_pb2.HandleRequest(), COMMAND],
        [_part(1), _of_another_stream(_part(2)), COMMAND],
        [_of_another_stream(_window(2)), COMMAND],
    ],
    ids=[
        "nothing",
        "cut short",
        "two commands",
        "an event after the command",
        "two snapshots",
        "a snapshot after an event",
        "an event twice",
        "events out of order",
        "events out of order in one book",
        "an event the snapshot covers",
        "an event after the window",
        "a window out of order",
        "a part this build does not know",
        "events of another stream",
        "a window of another stream",
    ],
)
def test_a_call_that_is_not_whole_decides_nothing(parts):
    err = _failure(HandleCall.gathered, parts)
    assert (err.code, err.grpc) == ("CALL_NOT_WHOLE", GrpcCode.INVALID_ARGUMENT)


@pytest.mark.parametrize(
    ("call", "bare"),
    [
        (HandleCall, handler_pb2.HandleRequest(command={})),
        (RecordCall, handler_pb2.RecordRequest(fact={})),
    ],
    ids=["command", "fact"],
)
def test_an_input_part_without_its_book_is_no_whole_call(call, bare):
    # Taken as a book of nothing it is a type nobody handles: the sender would
    # look for a handler, not for what it left out.
    err = _failure(call.gathered, [bare])
    assert (err.code, err.grpc) == ("CALL_NOT_WHOLE", GrpcCode.INVALID_ARGUMENT)


def test_a_whole_call_holds_its_parts_each_in_its_place():
    parts = [_snapshot(1), _part(2), _part(3), _window(2), COMMAND]
    call = HandleCall.gathered(parts)
    assert call.history.snapshot.sequence == fx.seq(1)
    assert [p.sequence.sequence for p in call.history.pages] == [2, 3]
    assert [p.sequence.sequence for p in call.window] == [2]
    assert call.history.cover == COMMAND.command.command.cover
    assert call.history.head() == 4


@pytest.mark.parametrize("size", [1, 2, 6])
@pytest.mark.parametrize(
    ("call", "request_", "last"),
    [
        (HandleCall, handler_pb2.HandleRequest, COMMAND),
        (RecordCall, handler_pb2.RecordRequest, fx.ledger_fact("Increased", 0)[-1]),
    ],
    ids=["command", "fact"],
)
def test_a_history_is_the_same_however_it_was_cut_into_books(
    call, request_, last, size
):
    # How many events go in one book is the coordinator's: what decides must see
    # nothing of it.
    books = [_book(*range(at, min(at + size, 6))) for at in range(0, 6, size)]
    if call is RecordCall:
        for book in books:
            book.cover.CopyFrom(last.fact.fact.cover)
    gathered = call.gathered([*(request_(history=book) for book in books), last])
    assert [p.sequence.sequence for p in gathered.history.pages] == list(range(6))


@pytest.mark.parametrize(
    "parts",
    [
        fx.policy_event_source(INCREASED, 0)[1:],
        [fx.policy_event_source(INCREASED, 0)[0]] * 2,
        [policy_pb2.ReactRequest()],
    ],
    ids=["no cover first", "two covers", "a part this build does not know"],
)
def test_a_delivery_without_its_one_cover_first_reaches_no_policy(parts):
    seen: list[int] = []
    err = _failure(fx.dispatch, fx.order_policy(seen), parts)
    assert (err.code, seen) == ("CALL_NOT_WHOLE", [])


# --- an edition ---------------------------------------------------------------------


def _on_edition(cover) -> None:
    cover.edition = "what-if"


def _command_on_edition(seen):
    parts = fx.increase_command(1)
    _on_edition(fx.input_book(parts).cover)
    fx.dispatch(fx.counter_aggregate(seen), parts)


def _fact_on_edition(seen):
    parts = fx.ledger_fact("Increased", 0)
    _on_edition(fx.input_book(parts).cover)
    fx.dispatch(fx.ledger_aggregate(seen, seen), parts)


def _policy_on_edition(seen):
    parts = fx.policy_event_source(INCREASED, 0)
    _on_edition(parts[0].cover)
    fx.dispatch(fx.order_policy(seen), parts)


def _projector_on_edition(seen):
    parts = fx.tracked_book("counter-1", [0])
    _on_edition(parts[0].cover)
    fx.dispatch(fx.tracking_projector(seen), parts)


def _refusal_on_edition(book):
    def refusal(seen):
        refused = fx.refused_reserve(order_pb2.StockShort())
        _on_edition(getattr(refused, book).cover)
        policy = PolicyDispatch("p").on_refused(lambda *args: seen.append(args))
        policy.handle_refusal(refused)

    return refusal


@pytest.mark.parametrize(
    "call",
    [
        _command_on_edition,
        _fact_on_edition,
        _policy_on_edition,
        _projector_on_edition,
        _refusal_on_edition("command"),
        _refusal_on_edition("trigger"),
    ],
)
def test_nothing_on_an_edition_reaches_business_code(call):
    seen: list = []
    err = _failure(call, seen)
    assert (err.code, err.grpc) == ("UNKNOWN_EDITION", GrpcCode.INVALID_ARGUMENT)
    assert err.extras == {"edition": "what-if"}
    assert seen == []


# --- an input that names its stream (component-options.md section 15) ---------------


def _shop(seen: list) -> AggregateDispatch:
    def handler(payload, _state, _ctx):
        seen.append(payload.type_url)
        return Emit()

    return (
        AggregateDispatch("shop", "shop", Rebuilder())
        .on_command("shop.v1.AddItem", handler)
        .on_fact("shop.v1.RecordShipmentDispatch", handler)
        .on_fact("shop.v1.RecordPriceSeen", handler)
    )


def _cover(root) -> types_pb2.Cover:
    return types_pb2.Cover(aggregate="shop", root=types_pb2.UUID(value=root.bytes))


def _add_item(order: types_pb2.UUID | None) -> list:
    payload = pack(marked.AddItem(order=order))
    book = types_pb2.CommandBook(cover=_cover(ORDER), page=fx.command_page(payload))
    return fx.handle_parts(book)


def _dispatched(shipment: str) -> list:
    payload = pack(marked.RecordShipmentDispatch(shipment=shipment))
    book = types_pb2.ReferenceBook(
        cover=_cover(ORDER), page=fx.fact_page(payload, "s-1")
    )
    return fx.record_parts(book)


@pytest.mark.parametrize(
    "parts",
    [_add_item(types_pb2.UUID(value=ORDER.bytes)), _dispatched("order-1")],
    ids=["a UUID that is the root", "a key that makes the root"],
)
def test_an_input_for_its_own_stream_is_handled(parts):
    seen: list = []
    fx.dispatch(_shop(seen), parts)
    assert len(seen) == 1


OTHER = compute_root("shop", "order-2")


@pytest.mark.parametrize(
    ("parts", "input_type", "key"),
    [
        (_add_item(types_pb2.UUID(value=OTHER.bytes)), "AddItem", str(OTHER)),
        (_add_item(None), "AddItem", ""),
        (_dispatched("order-2"), "RecordShipmentDispatch", "order-2"),
        (_dispatched(""), "RecordShipmentDispatch", ""),
    ],
    ids=["another UUID", "no UUID", "another key", "no key"],
)
def test_an_input_for_another_stream_is_not(parts, input_type, key):
    # Handled, one order's item would be in another order's history for good.
    seen: list = []
    err = _failure(fx.dispatch, _shop(seen), parts)
    assert err.code == "ANGZARR_REASON_NOT_ITS_STREAM"
    assert err.grpc == GrpcCode.INVALID_ARGUMENT
    assert err.extras == {
        "stream": f"shop/{ORDER}",
        "input_type": f"shop.v1.{input_type}",
        "key": key,
    }
    assert seen == []


def test_an_input_whose_root_cannot_be_read_is_undecodable():
    parts = _add_item(None)
    fx.input_book(parts).page.payload.value = b"\xff\xff\xff"
    err = _failure(fx.dispatch, _shop([]), parts)
    assert err.code == "ANGZARR_REASON_PAYLOAD_UNDECODABLE"
    assert err.extras["kind"] == "command"


# --- a format this package cannot read ----------------------------------------------


def _json(serialization) -> None:
    serialization.format = "json"


def _json_command(seen):
    parts = fx.increase_command(1)
    _json(fx.input_book(parts).page.serialization)
    fx.dispatch(fx.counter_aggregate(seen), parts)


def _json_event_of_history(seen):
    parts = fx.increase_command(1, prior=1)
    _json(parts[0].history.pages[0].serialization)
    fx.dispatch(fx.counter_aggregate(seen), parts)


def _json_snapshot(seen):
    parts = [*fx.starting_state_history(1, 0, 1), *fx.increase_command(1)]
    _json(parts[0].snapshot.serialization)
    fx.dispatch(fx.counter_aggregate(seen), parts)


def _json_reacted(seen):
    parts = fx.policy_event_source(INCREASED, 0)
    _json(parts[1].event.serialization)
    fx.dispatch(fx.order_policy(seen), parts)


def _json_projected(seen):
    parts = fx.tracked_book("counter-1", [0])
    _json(parts[1].event.serialization)
    fx.dispatch(fx.tracking_projector(seen), parts)


def _json_refusal(seen):
    refused = fx.refused_reserve(order_pb2.StockShort())
    _json(refused.serialization)
    policy = PolicyDispatch("p").on_refused(lambda *args: seen.append(args))
    policy.handle_refusal(refused)


@pytest.mark.parametrize(
    ("call", "type_name"),
    [
        (_json_command, "test.counter.IncreaseBy"),
        (_json_event_of_history, INCREASED),
        (_json_snapshot, "test.counter.CounterState"),
        (_json_reacted, INCREASED),
        (_json_projected, INCREASED),
        (_json_refusal, "orders.v1.StockShort"),
    ],
)
def test_a_payload_in_a_format_it_cannot_read_is_no_payload(call, type_name):
    # Read as protobuf, the bytes of another format decode to nonsense, or to
    # an empty message. A later build may read it, so it may be tried again.
    seen: list = []
    err = _failure(call, seen)
    assert err.code == "ANGZARR_REASON_FORMAT_UNSUPPORTED"
    assert err.grpc == GrpcCode.UNAVAILABLE
    assert err.extras["format"] == "json"
    assert err.extras["type_url"].rpartition("/")[2] == type_name
    assert seen == []


def test_protobuf_may_be_named():
    parts = fx.increase_command(1)
    fx.input_book(parts).page.serialization.format = "protobuf"
    assert fx.dispatch(fx.counter_aggregate([]), parts).HasField("accepted")


# --- the delete and the end of a stream (event-receivers.md section 2.2) ------------


def _deleted_page() -> types_pb2.EventPage:
    return fx.event_page(3, pack(types_pb2.StreamDeleted()))


def _ended_page() -> types_pb2.EventPage:
    page = types_pb2.EventPage(sequence=fx.seq(3))
    page.meta_event.ended.SetInParent()
    return page


ENDS = pytest.mark.parametrize(
    ("page", "name"), [(_deleted_page(), DELETED), (_ended_page(), ENDED)]
)
COVER = fx.cover_of("counter", "counter-1")


def _policy(**handlers) -> tuple:
    policy = PolicyDispatch("p")
    for name, handler in handlers.items():
        policy.on_event("counter", name, handler)
    return policy, fx.react_parts


def _projector(**handlers) -> tuple:
    projector = ProjectorDispatch("p", lambda: None)
    for name, handler in handlers.items():
        projector.on_event(name, lambda _p, e, c, handler=handler: handler(e, c))
    return projector, fx.project_parts


EVENT_HANDLERS = pytest.mark.parametrize("kind", [_policy, _projector])


def _unwritten(_event, _ctx):
    raise NotImplementedError("what to do when a counter is gone")


@ENDS
@EVENT_HANDLERS
@pytest.mark.parametrize("registered", [False, True])
def test_an_end_without_an_answer_is_unimplemented(kind, page, name, registered):
    # Passed over, a handler that keeps a list would keep the deleted for good,
    # and nobody would know. Registered: as the generated code leaves it.
    handler, parts = kind(**({name: _unwritten} if registered else {}))
    err = _failure(fx.dispatch, handler, parts(COVER, [page]))
    assert (err.code, err.grpc) == ("ANSWER_UNWRITTEN", GrpcCode.UNIMPLEMENTED)
    assert err.extras == {"event_type": name}


@ENDS
@EVENT_HANDLERS
def test_an_end_is_handed_to_its_handler(kind, page, name):
    seen: list = []

    def told(event, _ctx):
        seen.append((fx.type_name(event), current_page().sequence.sequence))
        return []

    handler, parts = kind(**{name: told})
    fx.dispatch(handler, parts(COVER, [page]))
    assert seen == [(name, 3)]


@EVENT_HANDLERS
def test_an_event_whose_handler_is_not_written_is_a_crash(kind):
    # Only the ends have an answer the generator leaves open.
    handler, parts = kind(**{INCREASED: _unwritten})
    page = fx.event_page(0, pack(counter_pb2.Increased()))
    err = _failure(fx.dispatch, handler, parts(COVER, [page]))
    assert err.grpc == GrpcCode.UNAVAILABLE


def test_an_aggregate_is_handed_no_end_and_records_one_unfolded():
    # A StreamEnded in its history is the platform's; one that it answers ends
    # its stream, and is no event of its state.
    ended = _part()
    ended.history.pages.append(_ended_page())

    def finish(_command, state, _ctx):
        return [counter_pb2.Increased(), end_stream()]

    folded: list = []
    rebuilder = Rebuilder(counter_pb2.CounterState)
    for name in (INCREASED, ENDED):
        rebuilder.apply_with_context(name, lambda _s, e, _c: folded.append(e))
    counter = AggregateDispatch("counter", "counter", rebuilder).on_command(
        "test.counter.IncreaseBy", finish
    )
    answer = fx.dispatch(counter, [ended, *fx.increase_command(1)])
    assert [fx.type_name(e) for e in answer.accepted.events] == [INCREASED, ENDED]
    assert [fx.type_name(e) for e in folded] == [INCREASED]
