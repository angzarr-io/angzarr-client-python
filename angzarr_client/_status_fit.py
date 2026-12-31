"""An error's status made to travel: text that is no valid UTF-8 replaced, and
the longest args cut to fit the headers it is sent in (angzarr-project
docs/design/diagnostics.md section 6). Its status, its key and every arg's name
arrive as they are."""

from __future__ import annotations

import re

from google.rpc import status_pb2

from .router.errors import CodedError

# The most bytes of headers a status is sent in: the least any gRPC client
# takes by default, 8 KiB, and where gRPC's C core, which Python's is, starts
# to refuse some. A client's own limit is not known here.
HEADERS = 8 * 1024

# What of HEADERS is left for the headers beside the message and the details:
# the response's own, and what is added on the way, a trace id say.
OTHERS = 1024

# What a header counts for beside its name and value (RFC 9113, section 6.5.2).
_HEADER = 32

# What a cut value ends with.
_CUT = "[...]"

# What a str may hold that UTF-8 cannot say.
_SURROGATE = re.compile("[\ud800-\udfff]")


def _fits(status: status_pb2.Status) -> bool:
    """Whether ``status`` arrives whatever the client. A byte of the message is
    at most three, percent-encoded; the details are base64."""
    message = len("grpc-message") + _HEADER + len(status.message.encode()) * 3
    encoded = (status.ByteSize() * 4 + 2) // 3
    details = len("grpc-status-details-bin") + _HEADER + encoded
    return message + details + OTHERS <= HEADERS


def _clean(text: object) -> str:
    return _SURROGATE.sub("\ufffd", str(text))


def shortened(value: str, most: int) -> str:
    """``value``, whole when it is at most ``most`` bytes, else its beginning
    and the mark of a cut, together at most that many."""
    whole = value.encode()
    if len(whole) <= most:
        return value
    return whole[: most - len(_CUT)].decode(errors="ignore") + _CUT


def fitted(error: CodedError) -> tuple[status_pb2.Status, bool]:
    """The status ``error`` travels as, and whether it says all of it. Every
    arg longer than the greatest length that makes it fit is cut to that
    length, the others whole. If it does not fit with every arg cut to its
    mark, there are too many for any status, and the key alone is sent, the
    class its caller decides on."""
    key = _clean(error.code)
    args = {_clean(name): _clean(value) for name, value in error.extras.items()}

    def at(most: int) -> status_pb2.Status:
        cut = {name: shortened(value, most) for name, value in args.items()}
        return CodedError(key, error.grpc, cut).status()

    whole = CodedError(key, error.grpc, args)
    if _fits(whole.status()):
        said = {name: str(value) for name, value in error.extras.items()}
        return whole.status(), said == args
    fitting, past = len(_CUT), HEADERS
    while past - fitting > 1:
        most = (fitting + past) // 2
        if _fits(at(most)):
            fitting = most
        else:
            past = most
    status = at(fitting)
    return (status if _fits(status) else CodedError(key, error.grpc).status()), False
