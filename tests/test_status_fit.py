"""How much of an error is cut, and what of its text is replaced, so that it
arrives.

Why it exists: a gRPC client takes 8 KiB of headers, and text that is no valid
UTF-8 is no protobuf string. An error that breaks either rule is not answered
shorter by gRPC, it is replaced by one of gRPC's own: the caller then decides on
another status, and the key is lost.
"""

from __future__ import annotations

import base64

import pytest
from google.rpc import error_details_pb2

from angzarr_client._status_fit import HEADERS, OTHERS, fitted, shortened
from angzarr_client.proto.io.angzarr.v1 import types_pb2
from angzarr_client.router import CodedError, GrpcCode

KEY = "LEDGER_WRITE_FAILED"


def _error(**sizes: int) -> CodedError:
    args = {name: "x" * size for name, size in sizes.items()}
    return CodedError(KEY, GrpcCode.INTERNAL, args)


def _counted(status) -> int:
    """What the status's two headers count for at the client (RFC 9113,
    section 6.5.2)."""
    details = base64.b64encode(status.SerializeToString()).rstrip(b"=")
    return (
        len("grpc-message") + 32 + len(status.message)
        + len("grpc-status-details-bin") + 32 + len(details)
    )  # fmt: skip


def _args(status) -> dict[str, str]:
    info = error_details_pb2.ErrorInfo()
    assert status.details[0].Unpack(info)
    assert info.reason == status.message
    return dict(info.metadata)


def test_a_status_fits_its_headers_and_fills_them_when_cut():
    # One over the limit is lost, and one cut further than it need be loses
    # text for nothing.
    room = HEADERS - OTHERS
    for size in range(0, 12 * 1024, 97):
        sent = _error(ext_err_txt=size, path=40)
        status, whole = fitted(sent)
        counted = _counted(status)
        assert counted <= room, f"{size}: {counted}"
        assert whole == (_args(status) == sent.extras)
        assert whole or counted > room - 128, f"{size}: {counted}"


def test_the_longest_args_are_cut_to_one_length():
    args = _args(fitted(_error(a=9000, b=5000, c=700))[0])
    assert len(args["a"]) == len(args["b"]) > 700
    assert args["a"].endswith("x[...]")
    assert args["c"] == "x" * 700


def test_the_typed_error_is_cut_as_the_flat_one():
    # The coordinator reads the typed one: cut in one place alone, the two
    # would tell of different errors.
    status, _ = fitted(_error(a=9000, c=5))
    typed = types_pb2.DiagnosticList()
    assert status.details[1].Unpack(typed)
    (item,) = typed.items
    assert item.code == KEY
    assert {arg.name: arg.text for arg in item.typed_args} == _args(status)


def test_an_error_cut_once_is_passed_on_as_it_is():
    # Each service it passes answers on it: a second cut would eat into what
    # the first left.
    first, _ = fitted(_error(ext_err_txt=64 * 1024))
    assert fitted(CodedError(KEY, first.code, _args(first))) == (first, True)


def test_an_error_of_too_many_args_arrives_as_its_key():
    args = {f"field-{n}": "x" for n in range(2000)}
    status, whole = fitted(CodedError("LEDGER_UNKNOWN", GrpcCode.NOT_FOUND, args))
    assert (status.code, status.message) == (GrpcCode.NOT_FOUND, "LEDGER_UNKNOWN")
    assert (_args(status), whole) == ({}, False)


@pytest.mark.parametrize(
    ("most", "left"),
    [(12, 4), (11, 2), (10, 1), (5, 0)],
)
def test_a_cut_falls_between_characters(most, left):
    euro = "\u20ac"
    whole = euro * 4
    assert shortened(whole, most) == (whole if left == 4 else euro * left + "[...]")


def test_text_that_is_no_utf8_is_cleaned():
    # os.fsdecode gives such text for a file name of another encoding.
    error = CodedError(KEY, extras={"path": "a\udcffb", "na\udcffme": "v"})
    status, _ = fitted(error)
    assert _args(status) == {"path": "a\ufffdb", "na\ufffdme": "v"}


def test_an_arg_that_is_no_text_travels_as_its_text():
    # A handler that passes a count of its own still gets its key answered.
    status, whole = fitted(CodedError(KEY, extras={"count": 3}))
    assert (_args(status), whole) == ({"count": "3"}, True)
