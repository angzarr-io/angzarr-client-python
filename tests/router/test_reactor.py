"""A reactor: the event handler that acts outside, with a verdict before each
act (angzarr-project docs/design/reactors.md).

Why it exists: an act outside cannot be taken back. A verdict that is not
asked, or that is taken for the wrong answer, does it twice or never. ``angzarr
probe`` has no input for a reactor, so its service is called here as its
coordinator calls it.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import grpc
import pytest

from angzarr import ComponentHost, describe
from angzarr.host import COMPONENT_SERVICE, REACTOR_SERVICE
from angzarr.proto.io.angzarr.component.v1 import reactor_pb2, reactor_pb2_grpc
from angzarr.proto.io.angzarr.v1 import types_pb2
from angzarr.router import (
    CodedError,
    Deliver,
    GrpcCode,
    PolicyDispatch,
    ReactorContext,
    ReactorDispatch,
    RetryableBug,
    RetryableStatus,
    Router,
    Skip,
    StreamRoot,
    alarm,
    command,
    fact,
    pack,
)

from . import contract as fx
from .gen import counter_pb2, order_pb2
from .test_host import started  # noqa: F401 - the fixture

INCREASED = "test.counter.Increased"
DELETED = "io.angzarr.v1.StreamDeleted"
ENDED = "io.angzarr.v1.StreamEnded"
SOURCE = StreamRoot("counter", uuid.UUID(bytes=fx.root_of("c-1")))
KEY = uuid.UUID(int=99)
META = fx.full_meta("cmd-1", "corr-1", "pi_1", "1.4.2", 1_700_000_000)
RESERVE = command(SOURCE, counter_pb2.Reserve())
BOOKED = order_pb2.RecordStockUnavailable(item="x")


def _page(event=None) -> types_pb2.EventPage:
    page = fx.event_page(7, pack(event or counter_pb2.Increased()))
    page.meta.CopyFrom(META)
    return page


def _ended() -> types_pb2.EventPage:
    page = types_pb2.EventPage(sequence=fx.seq(7), meta=META)
    page.meta_event.ended.SetInParent()
    return page


def _trigger(page=None, key=KEY.bytes) -> reactor_pb2.ReactorTrigger:
    book = types_pb2.EventBook(cover=SOURCE.cover(), pages=[page or _page()])
    return reactor_pb2.ReactorTrigger(trigger=book, key=types_pb2.UUID(value=key))


def _refusal() -> reactor_pb2.ReactorRefusal:
    refused = types_pb2.RefusedCommand(
        trigger=_trigger().trigger, refusal=pack(counter_pb2.ValueNotPositive())
    )
    refused.command.page.payload.CopyFrom(pack(counter_pb2.Reserve()))
    refused.command.page.produced.causation.sequence.CopyFrom(fx.seq(7))
    return reactor_pb2.ReactorRefusal(
        refusal=refused, key=types_pb2.UUID(value=KEY.bytes)
    )


def _asked(cause) -> reactor_pb2.VerdictRequest:
    if isinstance(cause, reactor_pb2.ReactorTrigger):
        return reactor_pb2.VerdictRequest(trigger=cause)
    return reactor_pb2.VerdictRequest(refusal=cause)


def _deliver(*_args) -> Deliver:
    return Deliver()


def _reactor(act=None, verdict=_deliver, **more) -> ReactorDispatch:
    return ReactorDispatch("r", **more).on_event(
        "counter", INCREASED, act or (lambda _e, _c: None), verdict
    )


def _failure(run, *args) -> CodedError:
    with pytest.raises(CodedError) as failed:
        run(*args)
    return failed.value


# --- what its functions are handed and what they answer -----------------------


def test_the_verdict_and_the_act_are_handed_the_same():
    # A verdict that sees less than the act cannot find what the act did.
    seen: list = []

    def verdict(event, ctx):
        seen.append((event, ctx))
        return Deliver()

    table = _reactor(lambda event, ctx: seen.append((event, ctx)), verdict)
    table.verdict(_asked(_trigger()))
    table.react(_trigger())
    event = pack(counter_pb2.Increased())
    context = ReactorContext(
        source_root=SOURCE,
        recorded_at=datetime.fromtimestamp(1_700_000_000, UTC),
        correlation_id=uuid.UUID(bytes=fx.root_of("corr-1")),
        meta=META,
        key=KEY,
        event=event,
    )
    assert seen == [(event, context)] * 2
    assert not hasattr(context, "sequence")


def test_an_act_answers_what_it_reports_naming_its_event():
    at = datetime(2027, 1, 1, tzinfo=UTC)
    owed = [RESERVE, fact(SOURCE, BOOKED), alarm(SOURCE, "turn", at)]
    answer = _reactor(lambda _e, _c: owed).react(_trigger())
    assert [o.WhichOneof("body") for o in answer.outputs] == [
        "command",
        "fact",
        "command",
    ]
    assert [o.cause for o in answer.outputs] == [fx.seq(7)] * 3


def test_an_act_may_report_nothing():
    assert not _reactor().react(_trigger()).outputs


def test_a_verdict_to_act_sends_nothing():
    answer = _reactor().verdict(_asked(_trigger()))
    assert answer == reactor_pb2.VerdictResponse(
        verdict=reactor_pb2.REACTOR_VERDICT_DELIVER
    )


def test_a_verdict_to_skip_sends_what_the_act_owed():
    # What it leaves out is lost, and nothing reports it.
    answer = _reactor(verdict=lambda _e, _c: Skip([RESERVE])).verdict(
        _asked(_trigger())
    )
    assert answer.verdict == reactor_pb2.REACTOR_VERDICT_SKIP
    (sent,) = answer.outputs
    assert sent.cause == fx.seq(7)
    assert sent.command == RESERVE.command


def test_a_verdict_to_skip_may_owe_nothing():
    answer = _reactor(verdict=lambda _e, _c: Skip()).verdict(_asked(_trigger()))
    assert answer == reactor_pb2.VerdictResponse(
        verdict=reactor_pb2.REACTOR_VERDICT_SKIP
    )


@pytest.mark.parametrize("answer", [None, True, Deliver, [Skip()]])
def test_an_answer_that_is_no_verdict_is_a_defect(answer):
    # A forgotten return is neither: guessed, the act runs twice or never.
    table = _reactor(verdict=lambda _e, _c: answer)
    err = _failure(table.verdict, _asked(_trigger()))
    assert (err.code, err.grpc) == (
        "ANGZARR_REASON_REACTOR_VERDICT_INVALID",
        GrpcCode.INTERNAL,
    )
    assert err.extras == {"component": "r", "verdict": "REACTOR_VERDICT_UNSPECIFIED"}


def test_a_verdict_that_cannot_be_reached_is_tried_again():
    def away(_event, _ctx):
        raise RetryableBug("book-away", RetryableStatus.UNAVAILABLE)

    err = _failure(_reactor(verdict=away).verdict, _asked(_trigger()))
    assert (err.grpc, err.extras) == (GrpcCode.UNAVAILABLE, {"cause": "book-away"})


def test_a_retryable_status_is_one_a_retryable_bug_takes():
    assert {s.name for s in RetryableStatus} == {
        "UNAVAILABLE",
        "DEADLINE_EXCEEDED",
        "RESOURCE_EXHAUSTED",
    }
    for status in RetryableStatus:
        assert RetryableBug("k", status).grpc == GrpcCode[status.name]


# --- events that it does not name, and the end of a stream ------------------------


def test_an_event_it_does_not_name_is_skipped():
    table = _reactor(verdict=lambda _e, _c: pytest.fail("not asked"))
    other = _trigger(_page(counter_pb2.CounterState()))
    assert table.verdict(_asked(other)).verdict == reactor_pb2.REACTOR_VERDICT_SKIP
    assert not table.react(other).outputs


ENDS = pytest.mark.parametrize(
    ("page", "name"),
    [(_page(types_pb2.StreamDeleted()), DELETED), (_ended(), ENDED)],
    ids=["deleted", "ended"],
)


def _unwritten(*_args):
    raise NotImplementedError


@ENDS
@pytest.mark.parametrize("registered", [False, True])
def test_an_end_that_nobody_wrote_fails_in_the_act(page, name, registered):
    # Skipped, what it made outside for the stream would stay for good.
    table = _reactor()
    if registered:
        table.on_event("counter", name, _unwritten, _unwritten)
    asked = table.verdict(_asked(_trigger(page)))
    assert asked.verdict == reactor_pb2.REACTOR_VERDICT_DELIVER
    err = _failure(table.react, _trigger(page))
    assert (err.code, err.grpc) == ("ANSWER_UNWRITTEN", GrpcCode.UNIMPLEMENTED)
    assert err.extras == {"event_type": name}


@ENDS
def test_an_end_needs_no_verdict_and_is_handed_to_its_act(page, name):
    seen: list = []
    table = _reactor().on_event("counter", name, lambda e, _c: seen.append(e))
    asked = table.verdict(_asked(_trigger(page)))
    assert asked.verdict == reactor_pb2.REACTOR_VERDICT_DELIVER
    table.react(_trigger(page))
    assert [fx.type_name(event) for event in seen] == [name]


def test_an_event_whose_verdict_is_not_written_is_a_crash():
    err = _failure(_reactor(verdict=_unwritten).verdict, _asked(_trigger()))
    assert err.grpc == GrpcCode.UNAVAILABLE


# --- a verdict is asked of whom ------------------------------------------------


def act(*_args):
    """What acts."""


def judge(*_args):
    """What judges."""
    return Skip()


def _by_hand(**table) -> ReactorDispatch:
    return ReactorDispatch("r", **table)


# Each table whose verdicts are not one for each act that is to have one, and
# the function that is told of: an act with none, or a verdict nobody asks.
UNJUDGED = {
    "event": lambda: _by_hand().on_event("counter", INCREASED, act),
    "refusal": lambda: _by_hand().on_refused(act),
    "event, by hand": lambda: _by_hand(events={INCREASED: act}),
    "refusal, by hand": lambda: _by_hand(refused=act),
}
NEVER_ASKED = {
    "event": lambda: _by_hand(idempotent=True).on_event(
        "counter", INCREASED, act, judge
    ),
    "refusal": lambda: _by_hand(idempotent=True).on_refused(act, judge),
    "event, by hand": lambda: _by_hand(verdicts={INCREASED: judge}),
    "refusal, by hand": lambda: _by_hand(refused_verdict=judge),
}


@pytest.mark.parametrize(
    ("table", "code", "function"),
    [(table, "VERDICT_MISSING", "act") for table in UNJUDGED.values()]
    + [(table, "VERDICT_NEVER_ASKED", "judge") for table in NEVER_ASKED.values()],
    ids=[*UNJUDGED, *(f"{name}, never asked" for name in NEVER_ASKED)],
)
def test_a_table_whose_verdicts_do_not_fit_its_acts_is_refused(table, code, function):
    # However it was filled. Used, it would act again after every crash, though
    # its author wrote what prevents that, or forgot to.
    for use in (
        lambda: ComponentHost(Router()).add_reactor(table(), None),
        lambda: table().react(_trigger()),
        lambda: table().verdict(_asked(_trigger())),
        lambda: table().verdict(_asked(_refusal())),
        lambda: table().handle_refusal(_refusal()),
    ):
        err = _failure(use)
        assert (err.code, err.grpc) == (code, GrpcCode.INTERNAL)
        assert err.extras == {"function": f"{__name__}.{function}"}


def test_what_is_registered_again_replaces_the_verdict_too():
    # The old one, asked before the new act, would say of another act that it
    # was done.
    table = _reactor().on_event("counter", ENDED, act, judge)
    table.on_event("counter", ENDED, act)
    asked = table.verdict(_asked(_trigger(_ended())))
    assert asked.verdict == reactor_pb2.REACTOR_VERDICT_DELIVER


def test_a_reactor_declared_idempotent_has_no_verdict():
    table = ReactorDispatch("r", idempotent=True)
    table.on_event("counter", INCREASED, act).on_refused(act)
    for cause in (_trigger(), _refusal()):
        answer = table.verdict(_asked(cause))
        assert answer.verdict == reactor_pb2.REACTOR_VERDICT_DELIVER


def yields(*_args):
    yield Deliver()


@pytest.mark.parametrize(
    "register",
    [
        lambda table: table.on_event("counter", INCREASED, act, yields),
        lambda table: table.on_refused(act, yields),
        lambda table: table.on_refused(yields, _deliver),
    ],
    ids=["verdict", "verdict on a refusal", "refusal"],
)
def test_a_function_that_yields_where_no_list_is_answered_is_refused(register):
    # Nothing would run it: the act would never be done.
    err = _failure(register, ReactorDispatch("r"))
    assert (err.code, err.extras["function"]) == (
        "FUNCTION_YIELDS",
        f"{__name__}.yields",
    )


# --- a refusal of what it sent ----------------------------------------------------


def _told(act, verdict=_deliver) -> ReactorDispatch:
    return _reactor().on_refused(act, verdict)


def test_a_refusal_is_handed_whole_and_answers_one_fact():
    seen: list = []

    def refused(command, refusal, ctx):
        seen.append((fx.type_name(command), fx.type_name(refusal), ctx.key, ctx.event))
        return BOOKED

    def verdict(command, refusal, ctx):
        refused(command, refusal, ctx)
        return Deliver()

    table = _told(refused, verdict)
    table.verdict(_asked(_refusal()))
    answer = table.handle_refusal(_refusal())
    assert answer.compensation == pack(BOOKED)
    names = ("test.counter.Reserve", "test.counter.ValueNotPositive")
    assert seen == [(*names, KEY, pack(counter_pb2.Increased()))] * 2


@pytest.mark.parametrize(
    ("pages", "place"), [(1, {"angzarr.event.sequence": 7}), (0, {})]
)
def test_a_crash_on_a_refusal_is_logged_with_the_event_if_there_is_one(
    caplog, pages, place
):
    # The first event of a stream is at 0, which would be taken for the cause.
    def refused(_command, _refusal, _ctx):
        raise KeyError("gone")

    request = _refusal()
    del request.refusal.trigger.pages[pages:]
    reactor = _reactor().on_refused(refused, lambda *_: Deliver())
    _failure(reactor.handle_refusal, request)
    [line] = caplog.records
    fields = {name: value for name, value in vars(line).items() if "." in name}
    assert fields.pop("angzarr.aggregate") == "counter"
    fields.pop("angzarr.root", None)
    assert fields == place


def test_a_refusal_may_be_answered_with_nothing():
    assert not _told(act).handle_refusal(_refusal()).HasField("compensation")


@pytest.mark.parametrize(("owed", "count"), [(BOOKED, 1), (None, 0)])
def test_a_skipped_refusal_sends_the_one_fact_it_owed(owed, count):
    table = _told(act, lambda *_args: Skip(owed))
    answer = table.verdict(_asked(_refusal()))
    assert answer.verdict == reactor_pb2.REACTOR_VERDICT_SKIP
    # Where it goes is the coordinator's: the stream that led to the command.
    expected = [fact(None, BOOKED)] * count
    assert list(answer.outputs) == expected


NO_FACT = {
    "a fact for a stream": fact(SOURCE, BOOKED),
    "a fact for no stream": fact(None, BOOKED),
    "a command": RESERVE,
    "an output packed": pack(fact(SOURCE, BOOKED)),
    "an alarm": alarm(SOURCE, "turn", datetime(2027, 1, 1, tzinfo=UTC)),
    "a list": [BOOKED],
}


@pytest.mark.parametrize("answer", NO_FACT.values(), ids=NO_FACT)
def test_an_answer_to_a_refusal_that_is_no_fact_is_refused(answer):
    # It goes to the stream that led to the command and to no other: one that
    # names a stream is no answer, and packed as it is, it would be recorded as a
    # fact of a type that nobody knows.
    def answers(*_args):
        return answer

    def skips(*_args):
        return Skip(answer)

    policy = PolicyDispatch("p").on_refused(answers)
    for use, function in (
        (lambda: _told(answers).handle_refusal(_refusal()), answers),
        (lambda: _told(act, skips).verdict(_asked(_refusal())), skips),
        (lambda: policy.handle_refusal(_refusal().refusal), answers),
    ):
        err = _failure(use)
        assert (err.code, err.grpc) == ("COMPENSATION_NO_FACT", GrpcCode.INTERNAL)
        assert err.extras["function"].endswith(function.__qualname__)


def test_a_refusal_that_it_has_no_function_for_is_its_defect():
    table = _reactor()
    asked = table.verdict(_asked(_refusal()))
    assert asked.verdict == reactor_pb2.REACTOR_VERDICT_DELIVER
    err = _failure(table.handle_refusal, _refusal())
    assert err.code == "ANGZARR_REASON_NO_REFUSAL_HANDLER"


# --- a call that is not whole -----------------------------------------------------


def _without_event() -> reactor_pb2.ReactorTrigger:
    trigger = _trigger()
    del trigger.trigger.pages[:]
    return trigger


@pytest.mark.parametrize("trigger", [_without_event(), _trigger(key=b"")])
def test_a_trigger_without_its_event_or_its_key_is_refused(trigger):
    # A key made up here would be the same for every event: an outside system
    # would take the second for the first, done.
    for run, request in (
        (_reactor().react, trigger),
        (_reactor().verdict, _asked(trigger)),
    ):
        err = _failure(run, request)
        assert (err.code, err.grpc) == ("CALL_NOT_WHOLE", GrpcCode.INVALID_ARGUMENT)


def test_a_verdict_asked_about_nothing_is_refused():
    err = _failure(_reactor().verdict, reactor_pb2.VerdictRequest())
    assert err.code == "CALL_NOT_WHOLE"


def test_a_trigger_of_an_edition_is_refused():
    # Acting outside for a trial of changed data is acting for real.
    trigger = _trigger()
    trigger.trigger.cover.edition = "what-if"
    for run, request in (
        (_reactor().react, trigger),
        (_reactor().verdict, _asked(trigger)),
    ):
        assert _failure(run, request).code == "UNKNOWN_EDITION"


def test_a_format_it_cannot_read_is_refused():
    trigger = _trigger()
    trigger.trigger.pages[0].serialization.format = "avro"
    for run, request in (
        (_reactor().react, trigger),
        (_reactor().verdict, _asked(trigger)),
    ):
        assert _failure(run, request).code == "ANGZARR_REASON_FORMAT_UNSUPPORTED"


# --- its descriptor and its service ---------------------------------------------------


@pytest.mark.parametrize("idempotent", [False, True])
def test_it_is_described_as_it_is_declared(idempotent):
    table = _reactor(idempotent=idempotent)
    table.sending("test.counter.Reserve", "io.angzarr.scheduler.v1.RecordAlarm")
    table.with_program_version("1.2.3")
    assert describe(table) == types_pb2.ComponentDescriptor(
        name="r",
        program_version="1.2.3",
        reactor=types_pb2.ReactorDescriptor(
            input_aggregates=["counter"],
            sends=["test.counter.Reserve", "io.angzarr.scheduler.v1.RecordAlarm"],
            shared_facts=["io.angzarr.scheduler.v1.RecordAlarm"],
            idempotent=idempotent,
        ),
    )


def test_it_is_served_as_its_coordinator_calls_it(started):  # noqa: F811
    table = _reactor(lambda _e, _c: [RESERVE]).on_refused(
        lambda *_args: BOOKED, lambda *_args: Skip(BOOKED)
    )
    host = ComponentHost(Router()).add_reactor(table, describe(table))
    channel = started(host)
    assert host.services == [COMPONENT_SERVICE, REACTOR_SERVICE]
    stub = reactor_pb2_grpc.ReactorServiceStub(channel)
    asked = stub.Verdict(iter([_asked(_trigger())]), timeout=5)
    assert asked.verdict == reactor_pb2.REACTOR_VERDICT_DELIVER
    acted = stub.React(iter([_trigger()]), timeout=5)
    assert [output.cause for output in acted.outputs] == [fx.seq(7)]
    asked = stub.Verdict(iter([_asked(_refusal())]), timeout=5)
    assert asked.verdict == reactor_pb2.REACTOR_VERDICT_SKIP
    told = stub.HandleRefusal(iter([_refusal()]), timeout=5)
    assert told.compensation == pack(BOOKED)
    for parts in ([], [_trigger(), _trigger()]):
        with pytest.raises(grpc.RpcError) as failed:
            stub.React(iter(parts), timeout=5)
        assert failed.value.details() == "CALL_NOT_WHOLE"
