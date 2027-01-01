"""What the router does around a projector's business code: one event, one
fresh projection, one answer naming the event, since the coordinator marks an
event as handled only on its own answer.
"""

from __future__ import annotations

import pytest

from angzarr.helpers import bytes_to_uuid_text
from angzarr.proto.io.angzarr.v1 import types_pb2
from angzarr.router import (
    CodedError,
    GrpcCode,
    ProjectorDispatch,
    RetryableBug,
    pack,
)

from . import contract as fx
from .gen import counter_pb2

INCREASED = "test.counter.Increased"


def _one(projector, aggregate="counter"):
    (answer,) = fx.dispatch(projector, fx.delivery(aggregate, 1))
    return answer


def _failed(projector) -> CodedError:
    with pytest.raises(CodedError) as failed:
        _one(projector)
    return failed.value


def _raising(error) -> ProjectorDispatch:
    def fold(_projection, _event, _ctx):
        raise error

    return ProjectorDispatch("p", lambda: None).on_event(INCREASED, fold)


def test_each_event_is_folded_alone_and_answered_by_its_sequence():
    # A count carried from one event to the next would come out as 1, 2, 3.
    answers = fx.dispatch(fx.counter_projector("counter"), fx.delivery("counter", 3))
    assert [a.sequence for a in answers] == [fx.seq(0), fx.seq(1), fx.seq(2)]
    assert [fx.projected_count(a) for a in answers] == [1, 1, 1]


def test_an_aggregate_it_does_not_list_is_not_folded():
    answer = _one(fx.counter_projector("counter"), "payment")
    assert fx.projected_count(answer) == 0


def test_without_a_finisher_nothing_is_published():
    assert list(_one(ProjectorDispatch("p", lambda: None)).publish) == []


@pytest.mark.parametrize(
    ("answered", "published"),
    [
        (None, []),
        (counter_pb2.Reserve(), ["/test.counter.Reserve"]),
        (pack(counter_pb2.Reserve()), ["/test.counter.Reserve"]),
        (
            [counter_pb2.Reserve(), counter_pb2.Increased()],
            ["/test.counter.Reserve", "/test.counter.Increased"],
        ),
    ],
)
def test_a_finisher_publishes_what_it_answers(answered, published):
    projector = ProjectorDispatch("p", lambda: None).finish(lambda _p, _b: answered)
    assert [p.type_url for p in _one(projector).publish] == published


def test_the_finisher_is_handed_a_book_of_the_one_event():
    books: list[types_pb2.EventBook] = []
    projector = ProjectorDispatch("p", lambda: None).finish(
        lambda _p, book: books.append(book)
    )
    fx.dispatch(projector, fx.tracked_book("counter-1", [4, 5]))
    assert [[p.sequence.sequence for p in book.pages] for book in books] == [[4], [5]]
    assert books[0].cover == fx.cover_of("counter", "counter-1")


def test_an_event_that_no_fold_takes_is_told_of_by_its_type(caplog):
    # It is answered as handled: the log alone says that nothing was done.
    # It follows what it has a fold for, so that is no fault, and no warning.
    with caplog.at_level("DEBUG", "angzarr.router.projector"):
        _one(ProjectorDispatch("p", lambda: None))
    line = caplog.records[0]
    assert (line.name, line.levelname) == ("angzarr.router.projector", "DEBUG")
    assert line.getMessage() == "event_without_handler"
    assert vars(line)["angzarr.message.type"] == "test.counter.Increased"


def test_a_fold_that_crashes_is_logged_with_the_event(caplog):
    # A reader sees by it that a traceback after this one is of the same event.
    fold = _raising(KeyError("gone"))
    with pytest.raises(CodedError):
        fx.dispatch(fold, fx.tracked_book("counter-1", [4]))
    [line] = caplog.records
    assert line.getMessage() == "applier_escaped"
    assert _place(line) == _PLACE


def test_a_finisher_that_crashes_is_logged_with_the_event(caplog):
    def finisher(_projection, _book):
        raise KeyError("gone")

    projector = ProjectorDispatch("p", lambda: None).finish(finisher)
    projector.on_event(INCREASED, lambda *_: None)
    with pytest.raises(CodedError):
        fx.dispatch(projector, fx.tracked_book("counter-1", [4]))
    [line] = caplog.records
    assert line.getMessage() == "handler_escaped"
    assert _place(line) == _PLACE


_ROOT = bytes_to_uuid_text(fx.cover_of("counter", "counter-1").root.value)
_PLACE = ("counter", _ROOT, 4)


def _place(line) -> tuple:
    fields = vars(line)
    stream = fields["angzarr.aggregate"], fields["angzarr.root"]
    return *stream, fields["angzarr.event.sequence"]


def test_a_failure_that_may_pass_is_answered_as_it_is():
    # Under FOLD_FAILED, which is INTERNAL, the event would be given up.
    err = _failed(_raising(RetryableBug("DB_AWAY", GrpcCode.UNAVAILABLE)))
    assert err.grpc == GrpcCode.UNAVAILABLE
    assert err.extras["cause"] == "DB_AWAY"


def test_a_fold_that_fails_otherwise_names_the_event():
    failing = fx.Fails("bug", code="NO_SUCH_ROW").fail()
    err = _failed(_raising(failing))
    assert (err.code, err.grpc) == ("ANGZARR_REASON_FOLD_FAILED", GrpcCode.INTERNAL)
    assert err.extras["sequence"] == "0"
    assert err.extras["cause.cause"] == "NO_SUCH_ROW"


def test_a_fold_that_crashes_may_be_tried_again():
    err = _failed(_raising(IndexError("boom")))
    assert err.grpc == GrpcCode.UNAVAILABLE
    assert err.extras == {"cause": "ANGZARR_REASON_HANDLER_PANICKED"}
