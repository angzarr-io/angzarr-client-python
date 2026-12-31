"""What a failing applier's fold names as its cause, against the Rust
router's (angzarr-router ``rebuild.rs``, ``applier_cause``), the reference.

Why these tests exist: ``ANGZARR_REASON_FOLD_FAILED`` carries its applier's
failure as ``cause`` args, and an operator reads the same args from every
router. Rust flattens a coded failure's WHOLE diagnostic, so a bug raised in
an applier is ``cause=ANGZARR_REASON_UNHANDLED_HANDLER_ERROR`` with the
bug's own key beneath (``cause.cause``); a refusal is its key; an unclassified
error names no cause. A crash is no failure of the fold: it is answered as a
crash, which may be tried again.
"""

from __future__ import annotations

import pytest

from angzarr_client.proto.io.angzarr.v1 import types_pb2
from angzarr_client.router import (
    Bug,
    CodedError,
    GrpcCode,
    History,
    Rebuilder,
    Refused,
    UnclassifiedError,
    pack,
)
from angzarr_client.router.errors import FOLD_FAILED, UNHANDLED_HANDLER_ERROR
from tests.router.gen import counter_pb2

STATE_URL = pack(counter_pb2.CounterState()).type_url
INCREASED_URL = pack(counter_pb2.Increased()).type_url


def _fold_with(failure: BaseException, code: str = FOLD_FAILED) -> CodedError:
    def applier(_state, _event, _ctx):
        raise failure

    rebuilder = Rebuilder(counter_pb2.CounterState).apply_with_context(
        "test.counter.Increased", applier
    )
    history = History(
        cover=types_pb2.Cover(aggregate="counter"),
        pages=[
            types_pb2.EventPage(
                event=pack(counter_pb2.Increased()),
                sequence=types_pb2.Sequence(sequence=3),
            )
        ],
    )
    with pytest.raises(CodedError) as err:
        rebuilder.rebuild(history)
    assert err.value.code == code
    return err.value


def _cause(err: CodedError) -> dict[str, str]:
    return {k: v for k, v in err.extras.items() if k.startswith("cause")}


def test_the_fold_names_the_page_and_the_state():
    err = _fold_with(UnclassifiedError("no"))
    assert err.extras["sequence"] == "3"
    assert err.extras["type_url"] == INCREASED_URL
    assert err.extras["state_type_url"] == STATE_URL


def test_a_bug_is_flattened_whole_beneath_the_cause():
    err = _fold_with(Bug("COUNTER_BROKEN", by="7"))
    assert _cause(err) == {
        "cause": "ANGZARR_REASON_UNHANDLED_HANDLER_ERROR",
        "cause.cause": "COUNTER_BROKEN",
        "cause.cause.by": "7",
    }


def test_a_coded_error_is_its_key_and_args():
    err = _fold_with(
        CodedError("ANGZARR_REASON_NO_HANDLERS_REGISTERED", None, {"x": "1"})
    )
    assert _cause(err) == {
        "cause": "ANGZARR_REASON_NO_HANDLERS_REGISTERED",
        "cause.x": "1",
    }


def test_a_refusal_is_its_key():
    err = _fold_with(Refused(counter_pb2.ValueNotPositive(n=0)))
    assert _cause(err) == {"cause": "test.counter.ValueNotPositive"}


def test_any_other_exception_is_a_crash():
    err = _fold_with(ValueError("boom"), UNHANDLED_HANDLER_ERROR)
    assert err.grpc == GrpcCode.UNAVAILABLE
    assert err.extras == {"cause": "ANGZARR_REASON_HANDLER_PANICKED"}


def test_an_unclassified_error_names_no_cause():
    assert _cause(_fold_with(UnclassifiedError("no"))) == {}
