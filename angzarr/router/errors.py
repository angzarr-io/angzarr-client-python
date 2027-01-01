"""The router's errors: a key, an argument map and a gRPC status, never text
(decision 14.37).

A business answer is never one of these (decision 14.124): a command's typed
refusal is :class:`Refused`, which a command handler raises and the router
answers OK, in ``HandleResponse``'s refused arm. Every outcome with no
business answer is a :class:`CodedError`: a bug (:class:`Bug`, and the
router's own keys) or a bug the handler marks retryable
(:class:`RetryableBug`). There is no untyped business rejection and no
handler-chosen ABORTED (ABORTED is the coordinator's alone): a key business
code raises of its own is a bug's cause. :class:`UnclassifiedError` is a
failure business code does not classify; any other exception escaping
business code is Python's panic, UNAVAILABLE
``ANGZARR_REASON_UNHANDLED_HANDLER_ERROR`` with cause
``ANGZARR_REASON_HANDLER_PANICKED`` (diagnostics.md section 3): logic that
crashes may pass.
What escaped is logged here, never answered. The router answers a status
and a key and never classifies them: the four classes are the
coordinator's (decision 14.42).
"""

from __future__ import annotations

import enum
import logging

from google.protobuf import any_pb2
from google.rpc import error_details_pb2, status_pb2

from .. import _times
from ..diagnostic import display
from ..proto.io.angzarr.v1 import reason_args, types_pb2
from ..proto.io.angzarr.v1.reasons_pb2 import AngzarrReason

_log = logging.getLogger(__name__)

# The reverse-DNS domain of every ErrorInfo the router answers.
ERROR_INFO_DOMAIN = "angzarr.io"

# The router's reason keys: core's AngzarrReason (angzarr-project
# proto/io/angzarr/v1/reasons.proto; decisions 14.44 and 14.104). A key on
# the wire is its value's full name, the prefix included
# ("ANGZARR_REASON_FOLD_FAILED"), never its number.
_key = AngzarrReason.Name
UNHANDLED_HANDLER_ERROR = _key(AngzarrReason.ANGZARR_REASON_UNHANDLED_HANDLER_ERROR)
HANDLER_PANICKED = _key(AngzarrReason.ANGZARR_REASON_HANDLER_PANICKED)
FOLD_FAILED = _key(AngzarrReason.ANGZARR_REASON_FOLD_FAILED)
FOLD_FAILED_EMITTED = _key(AngzarrReason.ANGZARR_REASON_FOLD_FAILED_EMITTED)
PAYLOAD_UNDECODABLE = _key(AngzarrReason.ANGZARR_REASON_PAYLOAD_UNDECODABLE)
FORMAT_UNSUPPORTED = _key(AngzarrReason.ANGZARR_REASON_FORMAT_UNSUPPORTED)
NOT_ITS_STREAM = _key(AngzarrReason.ANGZARR_REASON_NOT_ITS_STREAM)
UNKNOWN_COMMAND_TYPE = _key(AngzarrReason.ANGZARR_REASON_UNKNOWN_COMMAND_TYPE)
NO_FACT_HANDLER = _key(AngzarrReason.ANGZARR_REASON_NO_FACT_HANDLER)
NO_REFUSAL_HANDLER = _key(AngzarrReason.ANGZARR_REASON_NO_REFUSAL_HANDLER)
REACTOR_VERDICT_INVALID = _key(AngzarrReason.ANGZARR_REASON_REACTOR_VERDICT_INVALID)
NO_COMPONENT_OF_KIND = _key(AngzarrReason.ANGZARR_REASON_NO_COMPONENT_OF_KIND)
NO_HANDLERS_REGISTERED = _key(AngzarrReason.ANGZARR_REASON_NO_HANDLERS_REGISTERED)
DUPLICATE_COMPONENT = _key(AngzarrReason.ANGZARR_REASON_DUPLICATE_COMPONENT)

# The router's own keys, for what the spec gives none: a stream's delete or
# end that a handler has no answer for (event-receivers.md section 2.2), a
# cover naming an edition, a call whose parts do not make a whole one, an
# author's function that is async, or yields where it answers no list, an
# author's time that does not say its zone or cannot be held, a reactor's act that
# no verdict goes before, a verdict that nobody asks, and an answer to a refusal
# that is no fact.
ANSWER_UNWRITTEN = "ANSWER_UNWRITTEN"
UNKNOWN_EDITION = "UNKNOWN_EDITION"
CALL_NOT_WHOLE = "CALL_NOT_WHOLE"
FUNCTION_ASYNC = "FUNCTION_ASYNC"
FUNCTION_YIELDS = "FUNCTION_YIELDS"
TIME_WITHOUT_ZONE = _times.TIME_WITHOUT_ZONE
TIME_OUT_OF_RANGE = _times.TIME_OUT_OF_RANGE
VERDICT_MISSING = "VERDICT_MISSING"
VERDICT_NEVER_ASKED = "VERDICT_NEVER_ASKED"
COMPENSATION_NO_FACT = "COMPENSATION_NO_FACT"


class GrpcCode(enum.IntEnum):
    """The numeric gRPC status codes a coded error travels with."""

    UNKNOWN = 2
    INVALID_ARGUMENT = 3
    DEADLINE_EXCEEDED = 4
    NOT_FOUND = 5
    ALREADY_EXISTS = 6
    PERMISSION_DENIED = 7
    RESOURCE_EXHAUSTED = 8
    FAILED_PRECONDITION = 9
    ABORTED = 10
    OUT_OF_RANGE = 11
    UNIMPLEMENTED = 12
    INTERNAL = 13
    UNAVAILABLE = 14
    DATA_LOSS = 15


class RetryableStatus(enum.IntEnum):
    """The statuses a handler picks for a bug it marks retryable. Not
    interchangeable: UNAVAILABLE resend, DEADLINE_EXCEEDED resend only if
    idempotent, RESOURCE_EXHAUSTED wait longer."""

    UNAVAILABLE = GrpcCode.UNAVAILABLE
    DEADLINE_EXCEEDED = GrpcCode.DEADLINE_EXCEEDED
    RESOURCE_EXHAUSTED = GrpcCode.RESOURCE_EXHAUSTED


RETRYABLE = frozenset(GrpcCode(status) for status in RetryableStatus)


def _strings(args: dict[str, object]) -> dict[str, str]:
    return {name: str(value) for name, value in args.items()}


def flatten(name: str, key: str, args: dict[str, str]) -> dict[str, str]:
    """``key`` and ``args`` as a wrapped cause named ``name`` (decision
    14.37): the key under ``name``, each arg under ``<name>.<arg>``."""
    return {name: key, **{f"{name}.{arg}": value for arg, value in args.items()}}


def diagnostic(key: str, args: dict[str, str]) -> types_pb2.Diagnostic:
    """``key`` and ``args`` as a typed ``Diagnostic``: each arg as text, and a
    cause flattened into them (:func:`flatten`) nested again."""
    cause = reason_args.CAUSE
    under = f"{cause}."
    typed = types_pb2.Diagnostic(code=key)
    for name, value in args.items():
        if name != cause and not name.startswith(under):
            typed.typed_args.add(name=name, text=value)
    if cause in args:
        beneath = {
            name.removeprefix(under): value
            for name, value in args.items()
            if name.startswith(under)
        }
        nested = diagnostic(args[cause], beneath)
        typed.typed_args.add(name=cause, nested=nested)
    return typed


def declared_status(code: str) -> int:
    """The status a key travels with: a spec key's as its
    ``(io.angzarr.v1.reason)`` option's surface declares it (generated into
    ``reason_args.STATUSES``; decisions 14.65 and 14.104), INTERNAL for any
    other code (a handler's own, under a bug) and for a readiness key, which
    never travels as a status."""
    return reason_args.STATUSES.get(code) or GrpcCode.INTERNAL


class CodedError(Exception):
    """A key (``code``), a gRPC status (``grpc``) and an argument map
    (``extras``). Its text is the code then `` name=value`` per arg; English
    is rendered only where it is shown, from a catalog keyed by the code.
    The status, unless given, is the code's declared one
    (:func:`declared_status`)."""

    def __init__(
        self,
        code: str = "",
        grpc: int | None = None,
        extras: dict[str, str] | None = None,
    ):
        self.code = code
        self.grpc = int(declared_status(code) if grpc is None else grpc)
        self.extras = dict(extras or {})
        super().__init__(display(code, self.extras))

    def status(self) -> status_pb2.Status:
        """The ``google.rpc.Status`` this error travels as (diagnostics.md
        section 1): the key is its message and its ``ErrorInfo`` reason, the
        args its metadata; beside it the one error itself, typed, in a
        ``DiagnosticList``."""
        info = any_pb2.Any()
        info.Pack(
            error_details_pb2.ErrorInfo(
                reason=self.code, domain=ERROR_INFO_DOMAIN, metadata=self.extras
            )
        )
        typed = any_pb2.Any()
        typed.Pack(types_pb2.DiagnosticList(items=[diagnostic(self.code, self.extras)]))
        return status_pb2.Status(
            code=self.grpc, message=self.code, details=[info, typed]
        )


def bug(key: str, args: dict[str, str] | None = None) -> CodedError:
    """INTERNAL ``ANGZARR_REASON_UNHANDLED_HANDLER_ERROR``, ``key`` as its
    ``cause`` and each arg as ``cause.<arg>``."""
    return CodedError(
        UNHANDLED_HANDLER_ERROR, None, flatten(reason_args.CAUSE, key, args or {})
    )


def panicked() -> CodedError:
    """What business code that crashed is answered as: UNAVAILABLE
    ``ANGZARR_REASON_UNHANDLED_HANDLER_ERROR`` with cause
    ``ANGZARR_REASON_HANDLER_PANICKED``. A crash may pass."""
    cause = {reason_args.CAUSE: HANDLER_PANICKED}
    return CodedError(UNHANDLED_HANDLER_ERROR, GrpcCode.UNAVAILABLE, cause)


class Refused(Exception):
    """A command's TYPED refusal: one of its ``refuses`` messages (decision
    14.82), packed. It is the business's answer, never an error status
    (decision 14.124): a command handler raises it, and the router answers
    it OK in ``HandleResponse``'s refused arm, recording nothing. Only a
    command may refuse: raised by a fact's handler, a policy, a
    projector or an applier, it is a bug whose cause is its key,
    the refusal's fully-qualified type (C-0875). Its text is that key."""

    def __init__(self, refusal) -> None:
        self.packed = refusal if isinstance(refusal, any_pb2.Any) else pack(refusal)
        super().__init__(self.key)

    @property
    def key(self) -> str:
        """The refusal's fully-qualified type name."""
        return type_name(self.packed.type_url)

    def as_bug(self) -> CodedError:
        """The bug this refusal is where nothing may refuse."""
        return bug(self.key)


class Bug(CodedError):
    """A fatal bug: INTERNAL ``ANGZARR_REASON_UNHANDLED_HANDLER_ERROR``, the
    handler's key as its ``cause`` and each arg as ``cause.<arg>``."""

    def __init__(self, key: str, **args: object) -> None:
        cause = flatten(reason_args.CAUSE, key, _strings(args))
        super().__init__(UNHANDLED_HANDLER_ERROR, None, cause)


class RetryableBug(CodedError):
    """A retryable bug (a dependency is down, say):
    ``ANGZARR_REASON_UNHANDLED_HANDLER_ERROR`` under the status the handler
    picks, given positionally: a :class:`RetryableStatus`; any other is a :class:`ValueError`. Its key and args
    are the cause, as a :class:`Bug`'s."""

    def __init__(self, key: str, status: int, /, **args: object) -> None:
        if status not in RETRYABLE:
            names = ", ".join(sorted(code.name for code in RETRYABLE))
            raise ValueError(
                f"a retryable bug's status is one of ({names}), not {status!r}"
            )
        super().__init__(
            UNHANDLED_HANDLER_ERROR,
            status,
            flatten(reason_args.CAUSE, key, _strings(args)),
        )


class UnclassifiedError(Exception):
    """An error business code does not classify (Rust's unclassified
    handler error): ``ANGZARR_REASON_UNHANDLED_HANDLER_ERROR`` with no
    cause. Its text stays in the handler's log. Any OTHER exception escaping
    business code is a panic, cause ``ANGZARR_REASON_HANDLER_PANICKED``
    (decision 14.42)."""


def type_name(type_url: str) -> str:
    """The fully-qualified name a type URL names, whatever its prefix."""
    return type_url.rpartition("/")[2]


def pack(msg) -> any_pb2.Any:
    """``msg`` in an Any under the framework's bare-``/`` type-URL prefix."""
    return any_pb2.Any(
        type_url="/" + msg.DESCRIPTOR.full_name, value=msg.SerializeToString()
    )


def any_decode_error(type_url: str, cause: BaseException) -> CodedError:
    """DATA_LOSS ``ANGZARR_REASON_PAYLOAD_UNDECODABLE``: bytes that do not
    decode as the message ``type_url`` names (``message_type``), the protobuf
    runtime's own text carried verbatim as ``ext_err_txt``. What the payload
    is (``kind``) is the router's to add (:func:`of_kind`): it knows what it
    handed over."""
    return CodedError(
        PAYLOAD_UNDECODABLE,
        None,
        {
            reason_args.TYPE_URL: type_url,
            reason_args.MESSAGE_TYPE: type_name(type_url),
            reason_args.EXT_ERR_TXT: str(cause),
        },
    )


def of_kind(error: CodedError, kind: str) -> CodedError:
    """``error``, a payload that does not decode naming the ``kind`` of
    payload it is (``event``, ``command``, ``fact`` or ``snapshot``); any
    other error as it is."""
    if error.code != PAYLOAD_UNDECODABLE:
        return error
    return CodedError(error.code, error.grpc, {reason_args.KIND: kind, **error.extras})


def unknown_type(code: str, type_url: str) -> CodedError:
    """A type no handler claims, refused naming the type the router was
    given: the coordinator adds the type as sent (decision 14.39)."""
    return CodedError(code, None, {reason_args.TYPE_URL: type_url})


def escaped(
    exc: BaseException, kind: str = "event", place: dict[str, object] | None = None
) -> CodedError:
    """What an exception escaping business code that may not refuse is
    answered as: a coded error as itself (a payload of ``kind`` that does not
    decode naming it), a :class:`Refused` as the bug it
    is there, an :class:`UnclassifiedError` as
    ``ANGZARR_REASON_UNHANDLED_HANDLER_ERROR`` with no cause, anything else
    as a panic. Logs what escaped, with ``place``, the fields of the stream and
    the event that it was handed."""
    if isinstance(exc, CodedError):
        return of_kind(exc, kind)
    if isinstance(exc, Refused):
        return exc.as_bug()
    _log.error("handler_escaped", exc_info=exc, extra=place)
    if isinstance(exc, UnclassifiedError):
        return CodedError(UNHANDLED_HANDLER_ERROR)
    return panicked()


def as_cause(exc: BaseException, place: dict[str, object]) -> dict[str, str]:
    """A failing applier's or fold's failure as the ``cause`` args of the
    ``ANGZARR_REASON_FOLD_FAILED`` it causes, as Rust's router flattens it: a
    coded error's whole diagnostic (a :class:`Bug` is
    ``ANGZARR_REASON_UNHANDLED_HANDLER_ERROR`` with its own cause beneath,
    ``cause.cause``), a refusal's key, and none for an unclassified error,
    which is logged here, with ``place`` as :func:`escaped` has it. Any other exception is a crash, and raised as one
    (:func:`panicked`): it is no failure of the fold's own."""
    if isinstance(exc, CodedError):
        coded = of_kind(exc, "event")
        return flatten(reason_args.CAUSE, coded.code, coded.extras)
    if isinstance(exc, Refused):
        return {reason_args.CAUSE: exc.key}
    _log.error("applier_escaped", exc_info=exc, extra=place)
    if isinstance(exc, UnclassifiedError):
        return {}
    raise panicked() from None
