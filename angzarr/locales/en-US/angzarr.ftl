# English for angzarr's own codes (angzarr.error_codes.codes):
# each id is a code, its variables the code's details. A framework reason
# key's English is the spec's catalog (reasons.en-US.ftl, shipped with the
# generated protos; decision 14.60), never here. Rendered by
# angzarr.diagnostic.render where an error is shown; nothing on the
# wire uses it (decision 14.37).

## Validation

VALUE_NOT_POSITIVE = { $field } must be positive
VALUE_NOT_NON_NEGATIVE = { $field } must be non-negative
VALUE_EMPTY = { $field } must not be empty
COLLECTION_EMPTY = { $field } must not be empty
ENTITY_NOT_FOUND = entity not found
ENTITY_ALREADY_EXISTS = entity already exists
STATUS_MISMATCH = status does not match expected
STATUS_FORBIDDEN = status is the forbidden value

## Builder

COMMAND_TYPE_URL_MISSING = command type_url not set
COMMAND_PAYLOAD_MISSING = command payload not set
COMMAND_ID_MISSING = command id not set: name one with with_id
FACT_ID_MISSING = fact id not set: give an external_id or a fact_id, or mark the fields of its type that say which fact it is

## Conversion

PROTO_UUID_INVALID = { $field } is not a UUID
TIMESTAMP_PARSE_FAILED = the timestamp is not RFC 3339 ({ $ext_err_txt })

## Identity

DOMAIN_CONTAINS_COLON = domain "{ $domain }" must not contain ':'

## Transport / connection

CONNECTION_FAILED = connection failed
TRANSPORT_ERROR = transport error
GRPC_ERROR = grpc error

## Component host

HOST_SERVICE_UNNAMED = an application service needs its full service name
HOST_ALREADY_STARTED = the host is already started
CHILD_SOCKET_UNSET = a child needs its socket path in { $input }
CHILD_SOCKET_NOT_UTF8 = the child's socket path is not UTF-8 (bytes { $input })

## The router

ANSWER_UNWRITTEN = no answer is written for { $event_type }
UNKNOWN_EDITION = there is no edition "{ $edition }"
CALL_NOT_WHOLE = the call's parts are missing or out of place
FUNCTION_ASYNC = { $function } is async: nothing runs the coroutine it answers
FUNCTION_YIELDS = { $function } yields where no list is answered: nothing runs it
TIME_WITHOUT_ZONE = { $time } has no time zone: which instant it is cannot be told
VERDICT_MISSING = { $function } acts outside, and no verdict goes before it: give one, or declare the reactor idempotent
VERDICT_NEVER_ASKED = { $function } is a verdict that nobody asks: the reactor is declared idempotent, or has no act for it
COMPENSATION_NO_FACT = { $function } answers a refusal with something else than one fact's own message: it goes to the stream that led to the refused command, and names no other
TIME_OUT_OF_RANGE = the time { $time } cannot be held: a time is of the years 1 to 9999, in UTC
