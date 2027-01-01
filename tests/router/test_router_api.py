"""The router's error API and its one-component registry, beyond what the
handler-contract tier exercises.

Why it exists: every failure leaves the router as a key and its args under
the key's declared status, never text (decision 14.37). A typed refusal is
the business's answer, never a status (decision 14.124). What escapes
business code is logged, never answered. And one router hosts exactly one
component. A regression in any of these changes what the coordinator
sees, so each is pinned here at the API a handler author uses.
"""

from __future__ import annotations

import logging

import pytest
from google.protobuf import any_pb2
from google.protobuf.message import DecodeError
from google.rpc import error_details_pb2

from angzarr.proto.io.angzarr.v1 import reason_args, types_pb2
from angzarr.router import (
    AggregateDispatch,
    Bug,
    CodedError,
    EventCall,
    GrpcCode,
    HandleCall,
    Rebuilder,
    RecordCall,
    Refused,
    RetryableBug,
    Router,
    UnclassifiedError,
    any_decode_error,
    pack,
)
from angzarr.router import errors as router_errors
from angzarr.router.context import decode
from angzarr.validation import (
    require_exists,
    require_non_negative,
    require_not_empty,
    require_not_empty_str,
    require_not_exists,
    require_positive,
    require_status,
    require_status_not,
)

from . import contract as fx
from .gen import counter_pb2, order_pb2

_UNHANDLED = "ANGZARR_REASON_UNHANDLED_HANDLER_ERROR"


def _info(err: CodedError) -> error_details_pb2.ErrorInfo:
    info = error_details_pb2.ErrorInfo()
    assert err.status().details[0].Unpack(info)
    return info


def _raises(call, *args) -> CodedError:
    with pytest.raises(CodedError) as exc:
        call(*args)
    return exc.value


# --- coded errors ------------------------------------------------------------


def test_a_bare_coded_error_is_an_uncoded_internal_failure():
    err = CodedError()
    assert (err.code, err.grpc, err.extras, str(err)) == (
        "",
        GrpcCode.INTERNAL,
        {},
        "",
    )


def test_a_coded_error_keeps_a_copy_of_its_args():
    args = {"aggregate": "ledger"}
    err = CodedError("NOT_THERE", GrpcCode.NOT_FOUND, args)
    args["aggregate"] = "changed"
    assert err.extras == {"aggregate": "ledger"}
    assert err.grpc == GrpcCode.NOT_FOUND


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("3", "3"),
        ("", '""'),
        ("two words", '"two words"'),
        ("a=b", '"a=b"'),
        ('say "hi"', '"say \\"hi\\""'),
        ("back\\slash", '"back\\\\slash"'),
        ("tab\there", '"tab\there"'),
        ("Xy", "Xy"),
    ],
)
def test_its_text_is_its_code_then_its_args_quoted_to_parse_back(value, shown):
    err = CodedError("SEAT_TAKEN", extras={"seat": value, "table": "t1"})
    assert str(err) == f"SEAT_TAKEN seat={shown} table=t1"


def test_it_travels_as_a_status_whose_message_is_its_key():
    err = CodedError("SEAT_TAKEN", GrpcCode.ALREADY_EXISTS, {"seat": "3"})
    status = err.status()
    assert (status.code, status.message, len(status.details)) == (6, "SEAT_TAKEN", 2)
    info = _info(err)
    assert (info.reason, info.domain, dict(info.metadata)) == (
        "SEAT_TAKEN",
        "angzarr.io",
        {"seat": "3"},
    )


def _typed(err: CodedError) -> types_pb2.DiagnosticList:
    typed = types_pb2.DiagnosticList()
    assert err.status().details[1].Unpack(typed)
    return typed


def test_beside_it_travels_the_typed_error_with_its_cause_nested():
    # An ErrorInfo's metadata is flat text: a caller that wants the cause as an
    # error of its own reads it here, however deep it goes.
    err = CodedError(
        "OUTER",
        extras={
            "seat": "3",
            "cause": "MIDDLE",
            "cause.table": "t1",
            "cause.cause": "INNER",
        },
    )
    inner = types_pb2.Diagnostic(code="INNER")
    middle = types_pb2.Diagnostic(code="MIDDLE")
    middle.typed_args.add(name="table", text="t1")
    middle.typed_args.add(name="cause", nested=inner)
    outer = types_pb2.Diagnostic(code="OUTER")
    outer.typed_args.add(name="seat", text="3")
    outer.typed_args.add(name="cause", nested=middle)
    assert _typed(err) == types_pb2.DiagnosticList(items=[outer])


def test_every_router_key_is_raised_under_its_declared_status():
    # Decision 14.65: a key travels under the status its option declares;
    # a handler's own key, and an explicit status, are taken as given.
    # A key declaring no status (a readiness key, which never travels as a
    # status) is INTERNAL.
    assert reason_args.STATUSES
    for key in reason_args.ARGS:
        declared = reason_args.STATUSES.get(key)
        assert CodedError(key).grpc == (declared or GrpcCode.INTERNAL), key
    assert CodedError("A_HANDLERS_OWN_KEY").grpc == GrpcCode.INTERNAL
    explicit = CodedError("ANGZARR_REASON_NO_COMPONENT_OF_KIND", GrpcCode.INTERNAL)
    assert explicit.grpc == GrpcCode.INTERNAL


def test_a_bug_is_unhandled_handler_error_caused_by_its_key_and_args():
    err = Bug("LEDGER_OFFLINE", ledger="main", tries=2)
    assert (err.code, err.grpc) == (_UNHANDLED, GrpcCode.INTERNAL)
    assert err.extras == {
        "cause": "LEDGER_OFFLINE",
        "cause.ledger": "main",
        "cause.tries": "2",
    }


@pytest.mark.parametrize(
    "status",
    [GrpcCode.UNAVAILABLE, GrpcCode.DEADLINE_EXCEEDED, GrpcCode.RESOURCE_EXHAUSTED],
)
def test_a_retryable_bug_goes_out_under_the_status_it_picks(status):
    err = RetryableBug("LEDGER_OFFLINE", status, ledger="main")
    assert (err.code, err.grpc) == (_UNHANDLED, status)
    assert err.extras == {"cause": "LEDGER_OFFLINE", "cause.ledger": "main"}


@pytest.mark.parametrize(
    "status", [GrpcCode.INTERNAL, GrpcCode.ABORTED, GrpcCode.UNIMPLEMENTED]
)
def test_a_retryable_bug_outside_the_retryable_statuses_is_refused(status):
    # ABORTED is the coordinator's alone; INTERNAL is a plain Bug.
    with pytest.raises(ValueError, match="a retryable bug's status"):
        RetryableBug("X", status)


def test_a_typed_refusal_is_keyed_by_its_type_whatever_its_prefix():
    refusal = order_pb2.ItemOutOfStock(item="apple", on_hand=0)
    named = fx.fq(order_pb2.ItemOutOfStock)
    assert Refused(refusal).packed == pack(refusal)
    prefixed = any_pb2.Any(type_url=f"example.com/types/{named}")
    assert [Refused(refusal).key, Refused(prefixed).key] == [named, named]
    assert str(Refused(refusal)) == named


def test_a_typed_refusal_where_nothing_may_refuse_is_a_bug_caused_by_its_type():
    # C-0875: only a command may refuse.
    err = Refused(order_pb2.ItemOutOfStock(item="apple")).as_bug()
    assert (err.code, err.extras) == (
        _UNHANDLED,
        {"cause": "orders.v1.ItemOutOfStock"},
    )


def test_an_undecodable_payload_names_its_message_type_and_the_runtimes_text():
    err = any_decode_error(
        "example.com/types/test.counter.IncreaseBy", ValueError("bad wire")
    )
    assert (err.code, err.grpc) == (
        "ANGZARR_REASON_PAYLOAD_UNDECODABLE",
        GrpcCode.DATA_LOSS,
    )
    assert err.extras == {
        "type_url": "example.com/types/test.counter.IncreaseBy",
        "message_type": "test.counter.IncreaseBy",
        "ext_err_txt": "bad wire",
    }


def test_decode_carries_the_runtimes_own_text():
    with pytest.raises(DecodeError) as runtime:
        counter_pb2.IncreaseBy.FromString(b"\xff\xff\xff")
    err = _raises(decode, counter_pb2.IncreaseBy, b"\xff\xff\xff")
    assert err.extras == {
        "type_url": "/test.counter.IncreaseBy",
        "message_type": "test.counter.IncreaseBy",
        "ext_err_txt": str(runtime.value),
    }


def test_pack_uses_the_bare_slash_prefix():
    packed = pack(counter_pb2.IncreaseBy(n=2))
    assert packed.type_url == "/test.counter.IncreaseBy"
    assert counter_pb2.IncreaseBy.FromString(packed.value).n == 2


# --- what escapes business code ----------------------------------------------


def _aggregate(handler) -> Router:
    router = Router()
    router.register_aggregate(
        AggregateDispatch(
            "counter", "counter", Rebuilder(counter_pb2.CounterState)
        ).on_command(fx.fq(counter_pb2.IncreaseBy), handler)
    )
    return router


def _raising(exc):
    def handler(*_args):
        raise exc

    return handler


@pytest.mark.parametrize(
    ("escaped", "status", "extras"),
    [
        (UnclassifiedError("socket gone"), GrpcCode.INTERNAL, {}),
        (
            KeyError("socket gone"),
            GrpcCode.UNAVAILABLE,
            {"cause": "ANGZARR_REASON_HANDLER_PANICKED"},
        ),
    ],
)
def test_what_escapes_is_logged_never_answered(caplog, escaped, status, extras):
    with caplog.at_level(logging.ERROR, router_errors.__name__):
        err = _raises(
            fx.dispatch, _aggregate(_raising(escaped)), fx.increase_command(1)
        )
    assert (err.code, err.grpc, err.extras) == (_UNHANDLED, status, extras)
    [record] = caplog.records
    assert (record.msg, record.exc_info[1]) == ("handler_escaped", escaped)
    # The stream that it was sent to; a command has no place in it.
    assert vars(record)["angzarr.aggregate"] == "counter"
    assert "angzarr.event.sequence" not in vars(record)
    assert "socket gone" not in str(err)


def test_a_coded_error_escapes_as_itself():
    bug = Bug("LEDGER_OFFLINE")
    router = _aggregate(_raising(bug))
    assert _raises(fx.dispatch, router, fx.increase_command(1)) is bug


def test_a_typed_refusal_is_answered_ok_recording_nothing():
    refusal = order_pb2.ItemOutOfStock(item="apple")
    answer = fx.dispatch(_aggregate(_raising(Refused(refusal))), fx.increase_command(1))
    assert answer.WhichOneof("answer") == "refused"
    assert answer.refused == pack(refusal)


# Each validation helper failing inside a handler, and what the router
# answers for it: a bug caused by the helper's key and args.
_FAILING_HELPERS = [
    (lambda: require_exists(False, "player lookup"), "ENTITY_NOT_FOUND", "context"),
    (
        lambda: require_not_exists(True, "player create"),
        "ENTITY_ALREADY_EXISTS",
        "context",
    ),
    (lambda: require_positive(0, "amount"), "VALUE_NOT_POSITIVE", "field"),
    (lambda: require_non_negative(-1, "balance"), "VALUE_NOT_NON_NEGATIVE", "field"),
    (lambda: require_not_empty([], "items"), "COLLECTION_EMPTY", "field"),
    (lambda: require_not_empty_str("", "name"), "VALUE_EMPTY", "field"),
    (
        lambda: require_status("pending", "active", "must be active"),
        "STATUS_MISMATCH",
        "context",
    ),
    (
        lambda: require_status_not("closed", "closed", "already closed"),
        "STATUS_FORBIDDEN",
        "context",
    ),
]


@pytest.mark.parametrize(
    ("helper", "key", "arg"),
    _FAILING_HELPERS,
    ids=[key for _, key, _ in _FAILING_HELPERS],
)
def test_a_failing_validation_helper_is_answered_as_a_bug_it_causes(helper, key, arg):
    def handler(*_args):
        helper()

    err = _raises(fx.dispatch, _aggregate(handler), fx.increase_command(1))
    assert (err.code, err.grpc, err.extras["cause"]) == (
        _UNHANDLED,
        GrpcCode.INTERNAL,
        key,
    )
    assert set(err.extras) == {"cause", f"cause.{arg}"}


def test_an_interrupt_is_not_answered():
    with pytest.raises(KeyboardInterrupt):
        fx.dispatch(_aggregate(_raising(KeyboardInterrupt())), fx.increase_command(1))


# --- the router hosts one component --------------------------------------------

_EVENT = EventCall(types_pb2.Cover(), types_pb2.EventPage())

_DELIVERIES = {
    "dispatch_handle": HandleCall(types_pb2.CommandBook()),
    "dispatch_record": RecordCall(types_pb2.ReferenceBook()),
    "dispatch_react": _EVENT,
    "dispatch_handle_refusal": types_pb2.RefusedCommand(),
    "dispatch_project": _EVENT,
}

# The component kind each verb is for.
_KIND_OF = {
    "dispatch_handle": "aggregate",
    "dispatch_record": "aggregate",
    "dispatch_react": "policy",
    "dispatch_handle_refusal": "policy",
    "dispatch_project": "projector",
}


def _component(kind: str):
    return {
        "aggregate": lambda: fx.counter_aggregate([]),
        "policy": lambda: fx.order_policy([]),
        "projector": lambda: fx.counter_projector("counter"),
    }[kind]()


@pytest.mark.parametrize("verb", sorted(_DELIVERIES))
def test_a_router_hosting_nothing_refuses_every_delivery(verb):
    err = _raises(getattr(Router(), verb), _DELIVERIES[verb])
    assert (err.code, err.grpc) == (
        "ANGZARR_REASON_NO_HANDLERS_REGISTERED",
        GrpcCode.INTERNAL,
    )


@pytest.mark.parametrize("verb", sorted(_DELIVERIES))
def test_a_delivery_for_another_kind_is_unimplemented(verb):
    other = "projector" if _KIND_OF[verb] != "projector" else "aggregate"
    router = Router()
    router.register_aggregate(_component(other))
    err = _raises(getattr(router, verb), _DELIVERIES[verb])
    assert (err.code, err.grpc, err.extras) == (
        "ANGZARR_REASON_NO_COMPONENT_OF_KIND",
        GrpcCode.UNIMPLEMENTED,
        {},
    )


def test_a_closed_router_hosts_nothing_and_takes_a_component_again():
    with Router() as router:
        router.register_aggregate(fx.counter_aggregate([]))
    assert router.component is None
    err = _raises(fx.dispatch, router, fx.increase_command(1))
    assert err.code == "ANGZARR_REASON_NO_HANDLERS_REGISTERED"
    router.register_projector(fx.counter_projector("counter"))
    assert router.component is not None


@pytest.mark.parametrize("kind", ["policy", "projector"])
def test_a_second_component_is_refused_naming_both(kind):
    first = _component(kind)
    router = Router()
    getattr(router, f"register_{kind}")(first)
    err = _raises(router.register_aggregate, fx.counter_aggregate([]))
    assert (err.code, err.grpc, err.extras) == (
        "ANGZARR_REASON_DUPLICATE_COMPONENT",
        GrpcCode.INTERNAL,
        {"registered": first.name, "refused": "counter"},
    )
    assert router.component is first


def test_the_router_describes_nothing():
    # Decision 14.42: the descriptor is generated or describe()'s; the
    # router holds no descriptor logic.
    assert not hasattr(Router(), "component_descriptor")
    assert not hasattr(Router(), "describe")
