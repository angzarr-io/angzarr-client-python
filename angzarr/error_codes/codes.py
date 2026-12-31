"""SCREAMING_SNAKE event-type identifiers — the value of ``code`` on
every error this client constructs.

Each local code's English is this package's catalog,
``angzarr/locales/en-US/angzarr.ftl``. The component host's
codes are framework reason keys, each named by the generated reason enum
value it is, its English the spec's catalog (decision 14.60).
"""

from ..proto.io.angzarr.v1.reasons_pb2 import AngzarrReason

# Validation
VALUE_NOT_POSITIVE = "VALUE_NOT_POSITIVE"
VALUE_NOT_NON_NEGATIVE = "VALUE_NOT_NON_NEGATIVE"
VALUE_EMPTY = "VALUE_EMPTY"
COLLECTION_EMPTY = "COLLECTION_EMPTY"
ENTITY_NOT_FOUND = "ENTITY_NOT_FOUND"
ENTITY_ALREADY_EXISTS = "ENTITY_ALREADY_EXISTS"
STATUS_MISMATCH = "STATUS_MISMATCH"
STATUS_FORBIDDEN = "STATUS_FORBIDDEN"

# Builder
COMMAND_TYPE_URL_MISSING = "COMMAND_TYPE_URL_MISSING"
COMMAND_PAYLOAD_MISSING = "COMMAND_PAYLOAD_MISSING"
COMMAND_ID_MISSING = "COMMAND_ID_MISSING"

# A fact that names no id, whose type marks no parts of one
FACT_ID_MISSING = "FACT_ID_MISSING"

# Conversion
PROTO_UUID_INVALID = "PROTO_UUID_INVALID"
TIMESTAMP_PARSE_FAILED = "TIMESTAMP_PARSE_FAILED"

# Identity
DOMAIN_CONTAINS_COLON = "DOMAIN_CONTAINS_COLON"

# Transport / connection
CONNECTION_FAILED = "CONNECTION_FAILED"
TRANSPORT_ERROR = "TRANSPORT_ERROR"
GRPC_ERROR = "GRPC_ERROR"

# Component host: framework reason keys, core's AngzarrReason (angzarr-project
# proto/io/angzarr/v1/reasons.proto, decisions 14.44 and 14.104), each its
# enum value's full name, the prefix included.
# An error escaped a handler, or it failed as a bug; its cause names why
# (decision 14.37).
ANGZARR_REASON_UNHANDLED_HANDLER_ERROR = AngzarrReason.Name(
    AngzarrReason.ANGZARR_REASON_UNHANDLED_HANDLER_ERROR
)
# The cause of an ANGZARR_REASON_UNHANDLED_HANDLER_ERROR when an exception
# escaped.
ANGZARR_REASON_HANDLER_PANICKED = AngzarrReason.Name(
    AngzarrReason.ANGZARR_REASON_HANDLER_PANICKED
)
ANGZARR_REASON_NO_COMPONENTS_REGISTERED = AngzarrReason.Name(
    AngzarrReason.ANGZARR_REASON_NO_COMPONENTS_REGISTERED
)
# The client's own timeout, keyed as a server keys a deadline it cuts
# (decision 14.156; details: deadline).
ANGZARR_REASON_DEADLINE_PASSED = AngzarrReason.Name(
    AngzarrReason.ANGZARR_REASON_DEADLINE_PASSED
)
# An upcaster is its own sidecar host (decision 14.39): a host given a
# component and an upcaster is refused (details: component).
ANGZARR_REASON_UPCASTER_WITH_COMPONENT = AngzarrReason.Name(
    AngzarrReason.ANGZARR_REASON_UPCASTER_WITH_COMPONENT
)
# A host serves exactly one component; a second registration is refused
# (details: registered, refused).
ANGZARR_REASON_DUPLICATE_COMPONENT = AngzarrReason.Name(
    AngzarrReason.ANGZARR_REASON_DUPLICATE_COMPONENT
)

# Child process (angzarr.child; docs/design/child-protocol.md §1): a
# child given no socket path (details: input, the variable it reads), or
# one that is not UTF-8 (details: input, the path's bytes in hex), serves
# nothing.
CHILD_SOCKET_UNSET = "CHILD_SOCKET_UNSET"
CHILD_SOCKET_NOT_UTF8 = "CHILD_SOCKET_NOT_UTF8"

# The component host's own refusals to start.
HOST_SERVICE_UNNAMED = "HOST_SERVICE_UNNAMED"
HOST_ALREADY_STARTED = "HOST_ALREADY_STARTED"

# The router (angzarr.router.errors): what the spec gives no key for.
# A policy or a projector with no answer for a stream's delete or end
# (details: event_type), an input naming an edition (details: edition), a call
# whose parts are missing or out of place, and an author's function that is
# async where none may be, or yields where it answers no list (details: function).
ANSWER_UNWRITTEN = "ANSWER_UNWRITTEN"
UNKNOWN_EDITION = "UNKNOWN_EDITION"
CALL_NOT_WHOLE = "CALL_NOT_WHOLE"
FUNCTION_ASYNC = "FUNCTION_ASYNC"
FUNCTION_YIELDS = "FUNCTION_YIELDS"

# An author's or a caller's time that does not say its zone (details: time).
TIME_WITHOUT_ZONE = "TIME_WITHOUT_ZONE"
# A time that the other side cannot hold, Python's or the wire's (details: time).
TIME_OUT_OF_RANGE = "TIME_OUT_OF_RANGE"

# A reactor's act that no verdict goes before (details: function, the act).
VERDICT_MISSING = "VERDICT_MISSING"
# A reactor's verdict that is asked before no act (details: function, the
# verdict).
VERDICT_NEVER_ASKED = "VERDICT_NEVER_ASKED"
# What a policy or a reactor answers to a refusal, and is no fact (details:
# function).
COMPENSATION_NO_FACT = "COMPENSATION_NO_FACT"
