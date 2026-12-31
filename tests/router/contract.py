"""The handler-contract tier's business code (angzarr-project
features/handler-contract/fixture/FIXTURE.md), written against the router's
registration API by hand, and the deliveries a coordinator would build:
the Python twin of angzarr-router-conformance's ``src/lib.rs``.

The CounterAggregate, ledger, order policy and projectors are over
``counter.proto``; the order aggregate, the fulfillment process manager and
the order-fulfillment policy over ``order.proto``. Each records what its
business code saw in a list the steps hand it, so the steps can assert the
evidence the router hands it. None of this is router code.
"""

from __future__ import annotations

import pathlib
import uuid
from dataclasses import dataclass, field

from google.protobuf import any_pb2, text_format, timestamp_pb2

from angzarr_client.proto.io.angzarr.component.v1 import (
    command_handler_pb2 as handler_pb2,
)
from angzarr_client.proto.io.angzarr.component.v1 import (
    policy_pb2,
    process_manager_pb2,
    projector_pb2,
)
from angzarr_client.proto.io.angzarr.v1 import types_pb2
from angzarr_client.router import (
    AggregateDispatch,
    Bug,
    CommandContext,
    Emit,
    PageContext,
    PolicyDispatch,
    ProcessManagerDispatch,
    ProjectorDispatch,
    Reaction,
    Rebuilder,
    Refused,
    RetryableBug,
    UnclassifiedError,
    command,
    pack,
)
from angzarr_client.router.context import decode

from .gen import counter_pb2, order_pb2

FIXTURE = (
    pathlib.Path(__file__).resolve().parents[2]
    / "angzarr-project"
    / "features"
    / "handler-contract"
    / "fixture"
)

# The item an order applier cannot fold: a fold that fails on it is a
# handler bug (ANGZARR_REASON_FOLD_FAILED, ANGZARR_REASON_FOLD_FAILED_EMITTED).
ROTTEN = "rotten"

# The root business code names for the order policy's Reserve.
RESERVE_ROOT = "inv-7"


def fq(message) -> str:
    """A message class's fully-qualified name."""
    return message.DESCRIPTOR.full_name


def type_name(payload: any_pb2.Any) -> str:
    """The fully-qualified name ``payload``'s type URL names."""
    return payload.type_url.rsplit("/", 1)[-1]


def root_of(label: str) -> bytes:
    """A root for ``label``: UUID v5 (NAMESPACE_OID) of it."""
    return uuid.uuid5(uuid.NAMESPACE_OID, label).bytes


def uuid_of(label: str) -> types_pb2.UUID:
    """The wire UUID for ``label`` (:func:`root_of`)."""
    return types_pb2.UUID(value=root_of(label))


def cover_of(aggregate: str, label: str | None = None) -> types_pb2.Cover:
    """A cover in ``aggregate``, with the root for ``label`` when given."""
    cover = types_pb2.Cover(aggregate=aggregate)
    if label is not None:
        cover.root.CopyFrom(uuid_of(label))
    return cover


def txtpb(name: str, message):
    """A fixture skeleton from ``fixture/txtpb``, parsed whole."""
    return text_format.Parse((FIXTURE / "txtpb" / name).read_text(), message)


def seq(sequence: int) -> types_pb2.Sequence:
    return types_pb2.Sequence(sequence=sequence)


def event_page(sequence: int, event: any_pb2.Any) -> types_pb2.EventPage:
    """A page whose body is the aggregate event ``event``."""
    return types_pb2.EventPage(event=event, sequence=seq(sequence))


def command_page(payload: any_pb2.Any) -> types_pb2.CommandPage:
    """A client's command page carrying ``payload``, with no Handling."""
    page = types_pb2.CommandPage(payload=payload)
    page.client.SetInParent()
    return page


def fact_page(payload: any_pb2.Any, external_id: str) -> types_pb2.FactPage:
    """An external fact's page carrying ``payload``, from ``external_id``."""
    page = types_pb2.FactPage(payload=payload)
    page.external.external_id = external_id
    page.external.description = "conformance"
    return page


def accepted_of(answer) -> handler_pb2.Accepted | None:
    """A Handle or Record answer's accepted arm, None when it has none."""
    if answer is None or not answer.HasField("accepted"):
        return None
    return answer.accepted


def refused_of(answer) -> any_pb2.Any | None:
    """A Handle answer's typed refusal, None when it has none."""
    if answer is None or answer.WhichOneof("answer") != "refused":
        return None
    return answer.refused


# ---------------------------------------------------------------------------
# counter_dispatch.feature: the CounterAggregate
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Observed:
    """What the IncreaseBy handler saw: the historical evidence the router
    hands it and the rebuilt count."""

    next_sequence: int
    had_prior_events: bool
    count: int


def counter_aggregate(observed: list[Observed]) -> AggregateDispatch:
    """The CounterAggregate: Increased folds count += 1 (decoding, so a
    corrupt event fails the fold); IncreaseBy(n) emits n Increased, n == 0
    refused with ValueNotPositive; FailHard fails unclassified."""

    def increased(state, event, _ctx):
        decode(counter_pb2.Increased, event.value)
        state.count += 1

    def increase_by(cmd, state, ctx: CommandContext):
        observed.append(Observed(ctx.next_sequence, ctx.had_prior_events, state.count))
        n = decode(counter_pb2.IncreaseBy, cmd.value).n
        if n == 0:
            raise Refused(counter_pb2.ValueNotPositive(n=n))
        return Emit([counter_pb2.Increased() for _ in range(n)])

    def fail_hard(_cmd, _state, _ctx):
        raise UnclassifiedError("hard failure")

    rebuilder = Rebuilder(counter_pb2.CounterState).apply_with_context(
        fq(counter_pb2.Increased), increased
    )
    return (
        AggregateDispatch("counter", "counter", rebuilder)
        .on_command(fq(counter_pb2.IncreaseBy), increase_by)
        .on_command(fq(counter_pb2.FailHard), fail_hard)
    )


def increase_command(n: int) -> handler_pb2.HandleRequest:
    """The IncreaseBy skeleton with the scenario's ``n`` set by field."""
    request = txtpb("command_increase.txtpb", handler_pb2.HandleRequest())
    payload = request.command.page.payload
    inner = counter_pb2.IncreaseBy.FromString(payload.value)
    inner.n = n
    payload.value = inner.SerializeToString()
    return request


def failhard_command() -> handler_pb2.HandleRequest:
    return txtpb("command_failhard.txtpb", handler_pb2.HandleRequest())


def unhandled_command() -> handler_pb2.HandleRequest:
    return txtpb("command_unhandled.txtpb", handler_pb2.HandleRequest())


def _increased_skeleton() -> types_pb2.EventPage:
    return txtpb("event_increased.txtpb", types_pb2.EventPage())


def prior_history(n: int) -> types_pb2.EventBook | None:
    """``n`` prior increases: the Increased skeleton at consecutive
    sequences, the head after them; None for none."""
    if n == 0:
        return None
    pages = []
    for sequence in range(n):
        page = _increased_skeleton()
        page.sequence.CopyFrom(seq(sequence))
        pages.append(page)
    return types_pb2.EventBook(pages=pages, next_sequence=seq(n))


def corrupt_prior_history() -> types_pb2.EventBook:
    """One Increased whose bytes do not decode (a truncated varint)."""
    page = _increased_skeleton()
    page.event.value = b"\xff\xff\xff"
    return types_pb2.EventBook(pages=[page], next_sequence=seq(1))


def starting_state_history(count: int, sequence: int, event_at: int):
    """A starting state of ``count`` at ``sequence`` and one Increased at
    ``event_at``: the pages after the snapshot only (decision 14.40)."""
    page = _increased_skeleton()
    page.sequence.CopyFrom(seq(event_at))
    return types_pb2.EventBook(
        snapshot=types_pb2.Snapshot(
            state=pack(counter_pb2.CounterState(count=count)), sequence=seq(sequence)
        ),
        pages=[page],
        next_sequence=seq(event_at + 1),
    )


def with_type_url_prefix(
    request: handler_pb2.HandleRequest, prefix: str
) -> handler_pb2.HandleRequest:
    """``request`` with every Any type URL (the command's, its history's
    events') rewritten to ``prefix`` + the fully-qualified name."""

    def rewrite(payload: any_pb2.Any) -> None:
        payload.type_url = prefix + type_name(payload)

    rewrite(request.command.page.payload)
    if request.HasField("history"):
        for page in request.history.pages:
            rewrite(page.event)
    return request


# ---------------------------------------------------------------------------
# projector_dispatch.feature and context.feature: the projectors
# ---------------------------------------------------------------------------


class _Count:
    """The CounterProjector's projection: host state, read back out of the
    answer's projection."""

    def __init__(self) -> None:
        self.count = 0


def counter_projector(*aggregates: str) -> ProjectorDispatch:
    """The CounterProjector over ``aggregates``: each Increased folds into a
    running count, finished into a CounterProjectorState payload."""

    def increased(projection, event, _ctx):
        decode(counter_pb2.Increased, event.value)
        projection.count += 1

    def finish(projection, _book):
        return counter_pb2.CounterProjectorState(count=projection.count)

    return (
        ProjectorDispatch("counter-projector", _Count)
        .for_aggregates(*aggregates)
        .on_event(fq(counter_pb2.Increased), increased)
        .finish(finish)
    )


def delivery(aggregate: str, n: int) -> projector_pb2.ProjectRequest:
    """A run of ``n`` Increased events whose cover names ``aggregate``."""
    return projector_pb2.ProjectRequest(
        events=types_pb2.EventBook(
            cover=types_pb2.Cover(aggregate=aggregate),
            pages=[event_page(s, pack(counter_pb2.Increased())) for s in range(n)],
        )
    )


def projected_count(answer: projector_pb2.ProjectResponse) -> int:
    assert answer.HasField("projection"), "a projection"
    return counter_pb2.CounterProjectorState.FromString(answer.projection.value).count


def _read_back(ctx: PageContext) -> tuple:
    """What a handler's page context holds: its book's root, its sequence
    and its whole metadata."""
    root = ctx.cover.root.value if ctx.cover is not None else b""
    return (root, ctx.sequence.sequence, ctx.meta)


def tracking_projector(seen: list) -> ProjectorDispatch:
    """Every Increased fold records its book's root and its sequence."""

    def increased(_projection, _event, ctx: PageContext):
        root, sequence, _meta = _read_back(ctx)
        seen.append((root, sequence))

    return ProjectorDispatch("tracker", lambda: None).on_event(
        fq(counter_pb2.Increased), increased
    )


def metadata_projector(seen: list) -> ProjectorDispatch:
    """Every Increased fold records its event's whole context."""
    return ProjectorDispatch("tracker", lambda: None).on_event(
        fq(counter_pb2.Increased), lambda _p, _e, ctx: seen.append(_read_back(ctx))
    )


def tracked_book(label: str, sequences) -> projector_pb2.ProjectRequest:
    """A run of Increased events of counter root ``label`` at ``sequences``."""
    return projector_pb2.ProjectRequest(
        events=types_pb2.EventBook(
            cover=cover_of("counter", label),
            pages=[event_page(s, pack(counter_pb2.Increased())) for s in sequences],
        )
    )


# ---------------------------------------------------------------------------
# policy_dispatch.feature and context.feature: the order policy
# ---------------------------------------------------------------------------


def _reserve_output():
    return command(uuid_of(RESERVE_ROOT), counter_pb2.Reserve())


def order_policy(seen: list[int]) -> PolicyDispatch:
    """The order policy: each Increased of the counter becomes one Reserve
    for "inventory", rooted at :data:`RESERVE_ROOT`, recording its trigger's
    sequence."""

    def increased(_event, ctx: PageContext):
        seen.append(ctx.sequence.sequence)
        return [_reserve_output()]

    return PolicyDispatch("order-policy", "inventory").on_event(
        "counter", fq(counter_pb2.Increased), increased
    )


def metadata_policy(seen: list) -> PolicyDispatch:
    """The order policy reading back each Increased's whole context."""

    def increased(_event, ctx: PageContext):
        seen.append(_read_back(ctx))
        return [_reserve_output()]

    return PolicyDispatch("order-policy", "inventory").on_event(
        "counter", fq(counter_pb2.Increased), increased
    )


def policy_event_source(full_name: str, sequence: int) -> policy_pb2.ReactRequest:
    """React's request: a counter book holding one ``full_name`` event."""
    return policy_pb2.ReactRequest(
        events=types_pb2.EventBook(
            cover=types_pb2.Cover(aggregate="counter"),
            pages=[event_page(sequence, any_pb2.Any(type_url="/" + full_name))],
        )
    )


def full_meta(
    command_label: str, correlation: str, fact: str, program_version: str, second: int
) -> types_pb2.EventMeta:
    """An event's metadata, every field set: caused by the fact whose id is
    ``command_label``'s UUID and whose external id is ``fact``, in
    ``correlation``, under ``program_version``, recorded at ``second``."""
    meta = types_pb2.EventMeta(
        correlation_id=uuid_of(correlation),
        recorded_at=timestamp_pb2.Timestamp(seconds=second),
        rules_version=program_version,
    )
    meta.fact.fact_id.CopyFrom(uuid_of(command_label))
    meta.fact.external.external_id = fact
    return meta


def metadata_book(label: str, sequence: int, meta) -> types_pb2.EventBook:
    """One Increased of counter root ``label`` at ``sequence`` with ``meta``."""
    page = event_page(sequence, pack(counter_pb2.Increased()))
    page.meta.CopyFrom(meta)
    return types_pb2.EventBook(cover=cover_of("counter", label), pages=[page])


# ---------------------------------------------------------------------------
# context.feature: the ledger
# ---------------------------------------------------------------------------


def ledger_aggregate(covers: list, applied: list[int]) -> AggregateDispatch:
    """The ledger over CounterState: Increased folds and records its
    sequence; IncreaseBy records its cover and emits one Increased; the fact
    Increased is recorded as received, flagged by a CounterState of the
    count it brings the ledger to."""

    def increased(state, _event, ctx: PageContext):
        state.count += 1
        applied.append(ctx.sequence.sequence)

    def increase_by(_cmd, _state, ctx: CommandContext):
        covers.append(ctx.cover)
        return Emit.of(counter_pb2.Increased())

    def record(fact, state, _ctx):
        return Emit.of(fact, counter_pb2.CounterState(count=state.count + 1))

    rebuilder = Rebuilder(counter_pb2.CounterState).apply_with_context(
        fq(counter_pb2.Increased), increased
    )
    return (
        AggregateDispatch("ledger", "ledger", rebuilder)
        .on_command(fq(counter_pb2.IncreaseBy), increase_by)
        .on_fact(fq(counter_pb2.Increased), record)
    )


def ledger_command(label: str, sequences=()) -> handler_pb2.HandleRequest:
    """An IncreaseBy for the ledger root ``label``, over prior Increased
    events at ``sequences``."""
    request = handler_pb2.HandleRequest()
    request.command.cover.CopyFrom(cover_of("ledger", label))
    request.command.page.CopyFrom(command_page(pack(counter_pb2.IncreaseBy(n=1))))
    if sequences:
        request.history.CopyFrom(
            types_pb2.EventBook(
                pages=[event_page(s, pack(counter_pb2.Increased())) for s in sequences],
                next_sequence=seq(sequences[-1] + 1),
            )
        )
    return request


def ledger_fact(fact: str, prior: int) -> handler_pb2.RecordRequest:
    """A ``test.counter.<fact>`` fact (empty payload) for the ledger, over
    ``prior`` Increased events."""
    request = handler_pb2.RecordRequest()
    request.fact.cover.CopyFrom(cover_of("ledger", "ledger-1"))
    payload = any_pb2.Any(type_url=f"/test.counter.{fact}")
    request.fact.page.CopyFrom(fact_page(payload, "fact-1"))
    if prior:
        request.history.CopyFrom(
            types_pb2.EventBook(
                pages=[
                    event_page(s, pack(counter_pb2.Increased())) for s in range(prior)
                ],
                next_sequence=seq(prior),
            )
        )
    return request


# ---------------------------------------------------------------------------
# handling.feature: the order aggregate, the fulfillment process manager
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OrderObserved:
    """What business code saw when it ran: the type it handled, the item,
    the state's items (sorted) and when its input was accepted."""

    handled: str
    item: str
    items: tuple[str, ...]
    recorded_at: timestamp_pb2.Timestamp | None


@dataclass(frozen=True)
class Fails:
    """How a handler fails (decision 14.37). ``kind`` is one of refuses,
    price_moved, errs, panics, bug, retryable; ``logs`` is for the
    handler's own log and is handed to nothing that crosses a boundary."""

    kind: str
    item: str = ""
    on_hand: int = 0
    text: str = ""
    code: str = ""
    args: tuple[tuple[str, str], ...] = ()
    status: int = 0
    logs: str = ""

    def fail(self) -> BaseException:
        """The failure as business code raises it."""
        if self.kind == "refuses":
            return Refused(
                order_pb2.ItemOutOfStock(item=self.item, on_hand=self.on_hand)
            )
        if self.kind == "price_moved":
            return Refused(order_pb2.PriceMoved(item=self.item))
        if self.kind == "errs":
            return UnclassifiedError(self.text)
        if self.kind == "panics":
            return IndexError(self.text)
        if self.kind == "bug":
            return Bug(self.code, **dict(self.args))
        if self.kind == "retryable":
            return RetryableBug(self.code, self.status, **dict(self.args))
        raise AssertionError(f"no failure {self.kind}")

    def fail_as_bug(self) -> BaseException:
        """The failure as a FACT handler raises it: only a bug (decision
        14.121), so a refusal is the bug it becomes through its explicit
        conversion (``Refused.as_bug``, Rust's ``Bug::from_error``; C-0875)."""
        failure = self.fail()
        return failure.as_bug() if isinstance(failure, Refused) else failure


@dataclass
class OrderBehaviour:
    """How the order aggregate behaves in a scenario: its build version,
    how AddItem fails, what it returns ("item_added", "restock",
    "observe", "fails", "chain"), and the fact handler's ("recorded",
    "delivered_note", "fails")."""

    program_version: str = ""
    fails: Fails | None = None
    returns: str = "item_added"
    step_fails: Fails | None = None
    chain: int = 0
    fact: str = "recorded"
    fact_fails: Fails | None = None
    step_seen: list = field(default_factory=list)


def _items(state: order_pb2.OrderState) -> tuple[str, ...]:
    return tuple(sorted(state.items))


def order_rebuilder() -> Rebuilder:
    """ItemAdded bumps an item (failing on :data:`ROTTEN`), ItemDelivered
    records a delivery, OrderNoteAdded sets the notes."""

    def item_added(state, event, _ctx):
        item = decode(order_pb2.ItemAdded, event.value).item
        if item == ROTTEN:
            raise UnclassifiedError(f"cannot fold the {ROTTEN} item")
        state.items[item] += 1

    def delivered(state, event, _ctx):
        state.delivered.append(decode(order_pb2.ItemDelivered, event.value).item)

    def note_added(state, event, _ctx):
        state.notes = decode(order_pb2.OrderNoteAdded, event.value).note

    return (
        Rebuilder(order_pb2.OrderState)
        .apply_with_context(fq(order_pb2.ItemAdded), item_added)
        .apply_with_context(fq(order_pb2.ItemDelivered), delivered)
        .apply_with_context(fq(order_pb2.OrderNoteAdded), note_added)
    )


def note(text: str) -> any_pb2.Any:
    return pack(order_pb2.OrderNoteAdded(note=text))


def restock_step(item: str):
    """The restock step of C-0848 and C-0853: OrderNoteAdded "restock
    <item>" while the item's quantity is 1 and no such note is in the
    state."""

    def step(state, _ctx):
        wanted = f"restock {item}"
        if state.items.get(item) == 1 and state.notes != wanted:
            return Emit.of(note(wanted))
        return Emit()

    return step


def _chain(n: int) -> Emit:
    """``n`` chained steps, each recording one OrderNoteAdded "note k" and
    continuing to the next."""

    def link(k: int):
        def step(_state, _ctx):
            following = link(k + 1) if k < n else None
            return Emit([note(f"note {k}")], following)

        return step

    return Emit([], link(1) if n else None)


def _add_item_emit(item: str, behaviour: OrderBehaviour) -> Emit:
    added = [pack(order_pb2.ItemAdded(item=item))]
    returns = behaviour.returns
    if returns == "restock":
        return Emit(added, restock_step(item))
    if returns == "observe":

        def observe(state, ctx):
            behaviour.step_seen.append(
                OrderObserved("step", "", _items(state), ctx.recorded_at)
            )

        return Emit(added, observe)
    if returns == "fails":

        def failing(_state, _ctx):
            raise behaviour.step_fails.fail()

        return Emit(added, failing)
    if returns == "chain":
        return Emit(added, lambda _state, _ctx: _chain(behaviour.chain))
    return Emit(added)


def order_aggregate(behaviour: OrderBehaviour, seen: list) -> AggregateDispatch:
    """The order aggregate (aggregate "order") behaving as ``behaviour``:
    AddItem records what business code saw, then fails or answers its Emit;
    Acknowledge answers no events; the fact ItemDelivered is recorded as
    received (or as ``behaviour.fact`` says)."""

    def add_item(cmd, state, ctx: CommandContext):
        item = decode(order_pb2.AddItem, cmd.value).item
        seen.append(OrderObserved(type_name(cmd), item, _items(state), ctx.recorded_at))
        if behaviour.fails is not None:
            raise behaviour.fails.fail()
        return _add_item_emit(item, behaviour)

    def item_delivered(payload, state, ctx: CommandContext):
        # A payload that does not decode is ANY_DECODE_FAILED, naming its
        # message type (C-0670).
        item = decode(order_pb2.ItemDelivered, payload.value).item
        seen.append(
            OrderObserved(type_name(payload), item, _items(state), ctx.recorded_at)
        )
        if behaviour.fact == "fails":
            raise behaviour.fact_fails.fail_as_bug()
        if behaviour.fact == "delivered_note":
            delivered = f"delivered {item}"
            return Emit([payload], lambda _state, _ctx: Emit.of(note(delivered)))
        return Emit.of(payload)

    return (
        AggregateDispatch("order", "order", order_rebuilder())
        .with_program_version(behaviour.program_version)
        .on_command(fq(order_pb2.AddItem), add_item)
        .on_command(fq(order_pb2.Acknowledge), lambda _c, _s, _x: Emit())
        .on_fact(fq(order_pb2.ItemDelivered), item_delivered)
    )


def _order_event(kind: str, value: str) -> any_pb2.Any:
    if kind == "ItemAdded":
        return pack(order_pb2.ItemAdded(item=value))
    if kind == "OrderNoteAdded":
        return note(value)
    raise AssertionError(f"no order event {kind}")


def order_history(history, snapshot=None) -> types_pb2.EventBook:
    """The order stream "order-1" of ``history`` ((kind, value) at
    sequences 0..) over an optional delivered snapshot."""
    book = types_pb2.EventBook(
        cover=cover_of("order", "order-1"),
        pages=[
            event_page(s, _order_event(kind, value))
            for s, (kind, value) in enumerate(history)
        ],
        next_sequence=seq(len(history)),
    )
    if snapshot is not None:
        book.snapshot.CopyFrom(snapshot)
    return book


def order_command(
    name: str, item: str, history=(), snapshot=None
) -> handler_pb2.HandleRequest:
    """An ``orders.v1.<name>`` command for ``item`` (every orders.v1
    command carries its item in field 1) over ``history``."""
    request = handler_pb2.HandleRequest(history=order_history(history, snapshot))
    request.command.cover.CopyFrom(cover_of("order", "order-1"))
    payload = any_pb2.Any(
        type_url=f"/orders.v1.{name}",
        value=order_pb2.AddItem(item=item).SerializeToString(),
    )
    request.command.page.CopyFrom(command_page(payload))
    return request


def order_fact(name: str, item: str, history=()) -> handler_pb2.RecordRequest:
    """An ``orders.v1.<name>`` fact for ``item``, in a reference book over
    ``history``."""
    request = handler_pb2.RecordRequest(history=order_history(history))
    request.fact.cover.CopyFrom(cover_of("order", "order-1"))
    payload = any_pb2.Any(
        type_url=f"/orders.v1.{name}",
        value=order_pb2.ItemDelivered(item=item).SerializeToString(),
    )
    request.fact.page.CopyFrom(fact_page(payload, "delivery-1"))
    return request


def order_snapshot(items, program_version: str) -> types_pb2.Snapshot:
    """A delivered snapshot of OrderState holding ``items``, recorded under
    ``program_version`` (which the router never judges)."""
    state = order_pb2.OrderState()
    for item in items:
        state.items[item] = 1
    return types_pb2.Snapshot(
        sequence=seq(0), state=pack(state), rules_version=program_version
    )


def read_order_state(image: any_pb2.Any) -> tuple:
    """An order state image read back: its type URL, its items (sorted)
    with their quantities, its delivered items and its notes."""
    state = order_pb2.OrderState.FromString(image.value)
    return (
        image.type_url,
        sorted(state.items.items()),
        list(state.delivered),
        state.notes,
    )


def fulfillment_pm(program_version: str, sends: bool) -> ProcessManagerDispatch:
    """The fulfillment process manager: each OrderPlaced answers one
    FulfillmentStarted (folded into ``placed``) and, when ``sends``, one
    ReserveStock for the inventory rooted at :data:`RESERVE_ROOT`."""

    def started(state, _event, _ctx):
        state.placed += 1

    def placed(_event, _state, _ctx):
        outputs = (
            [command(uuid_of(RESERVE_ROOT), order_pb2.ReserveStock(item="apple"))]
            if sends
            else []
        )
        return Reaction(events=[order_pb2.FulfillmentStarted()], outputs=outputs)

    rebuilder = Rebuilder(order_pb2.FulfillmentState).apply_with_context(
        fq(order_pb2.FulfillmentStarted), started
    )
    return (
        ProcessManagerDispatch("fulfillment", "fulfillment", rebuilder)
        .with_program_version(program_version)
        .on_event(fq(order_pb2.OrderPlaced), placed)
    )


def order_placed_book(sequences) -> types_pb2.EventBook:
    """The order stream "order-1": OrderPlaced events at ``sequences``."""
    return types_pb2.EventBook(
        cover=cover_of("order", "order-1"),
        pages=[event_page(s, pack(order_pb2.OrderPlaced())) for s in sequences],
    )


def order_placed_delivery(sequences) -> process_manager_pb2.ProcessManagerRequest:
    """The fulfillment PM's request: OrderPlaced at ``sequences``, over its
    instance's stream with no prior events."""
    return process_manager_pb2.ProcessManagerRequest(
        events=order_placed_book(sequences),
        history=types_pb2.EventBook(cover=cover_of("fulfillment", "order-1")),
    )


# ---------------------------------------------------------------------------
# Hosting: the build version the test hosts declare, and each table with its
# descriptor, as a host registers a component.
# ---------------------------------------------------------------------------

TEST_PROGRAM_VERSION = "0.0.0+test"


def described(dispatch, program_version: str = TEST_PROGRAM_VERSION) -> tuple:
    """``dispatch`` and the descriptor ``describe`` builds for it, as a
    host of ``program_version`` registers a component."""
    from angzarr_client import describe

    return dispatch, describe(dispatch, program_version=program_version)
