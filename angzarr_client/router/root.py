"""Whether an input names the stream it was sent to (angzarr-project
docs/design/component-options.md section 15).

The one field of a command or a fact marked ``(io.angzarr.v1.root)`` names its
stream's root: a string is a natural key under the aggregate, a UUID the root
itself. The coordinator reads no business message, so the component library
compares the field with the Cover, before the author's code is called.
"""

from __future__ import annotations

import uuid

from google.protobuf import any_pb2, message_factory
from google.protobuf.descriptor import FieldDescriptor
from google.protobuf.message import DecodeError

from .._ids import message_named, natural_root
from ..proto.io.angzarr.v1 import options_pb2, reason_args, types_pb2
from .errors import NOT_ITS_STREAM, CodedError, any_decode_error, of_kind, type_name


def root_field(message) -> FieldDescriptor | None:
    """The field of ``message`` (a message descriptor) marked ``(root)``."""
    marked = (
        field
        for field in message.fields
        if field.GetOptions().Extensions[options_pb2.root]
    )
    return next(marked, None)


def check_stream(
    aggregate: str, kind: str, payload: any_pb2.Any, cover: types_pb2.Cover
) -> None:
    """``ANGZARR_REASON_NOT_ITS_STREAM`` if ``payload``, a ``kind``, marks a
    root field that names another stream than ``cover``'s, or none."""
    message = message_named(type_name(payload.type_url))
    field = root_field(message) if message is not None else None
    if field is None:
        return
    held = message_factory.GetMessageClass(message)()
    try:
        held.ParseFromString(payload.value)
    except DecodeError as exc:
        raise of_kind(any_decode_error(payload.type_url, exc), kind) from None
    key, root = _named(aggregate, getattr(held, field.name))
    if root is not None and root == cover.root.value:
        return
    raise CodedError(
        NOT_ITS_STREAM,
        extras={
            reason_args.STREAM: f"{cover.aggregate}/{_text(cover.root.value)}",
            reason_args.INPUT_TYPE: message.full_name,
            reason_args.KEY: key,
        },
    )


def _named(aggregate: str, value) -> tuple[str, bytes | None]:
    """A root field's ``value`` as text, and the root it names; none for an
    empty one."""
    if isinstance(value, str):
        return value, natural_root(aggregate, value).bytes if value else None
    return _text(value.value), value.value or None


def _text(root: bytes) -> str:
    return str(uuid.UUID(bytes=root)) if len(root) == 16 else root.hex()
