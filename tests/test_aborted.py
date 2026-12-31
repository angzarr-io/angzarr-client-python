"""The is_aborted() error predicate for a stale expected sequence (ABORTED;
command_handler.proto status codes)."""

from __future__ import annotations

import grpc
import pytest

from angzarr_client import (
    ClientError,
    CommandRejectedError,
    GRPCError,
)


class _RpcError(grpc.RpcError):
    def __init__(self, code):
        self._code = code

    def code(self):
        return self._code

    def details(self):
        return "stale"


@pytest.mark.parametrize(
    ("code", "aborted"),
    [
        (grpc.StatusCode.ABORTED, True),
        (grpc.StatusCode.FAILED_PRECONDITION, False),
        (grpc.StatusCode.UNAVAILABLE, False),
        (grpc.StatusCode.INVALID_ARGUMENT, False),
    ],
)
def test_is_aborted_is_the_aborted_status_only(code, aborted):
    assert GRPCError(_RpcError(code)).is_aborted() is aborted


def test_errors_that_are_not_statuses_are_not_aborted():
    assert ClientError("x").is_aborted() is False


@pytest.mark.parametrize(
    ("status", "aborted"),
    [("ABORTED", True), ("FAILED_PRECONDITION", False), ("INVALID_ARGUMENT", False)],
)
def test_a_command_rejection_is_aborted_by_its_status(status, aborted):
    assert CommandRejectedError("stale", status).is_aborted() is aborted
