"""The ids angzarr derives (angzarr-project
docs/design/identity-and-streams.md section 3), as the router and the clients
both derive them: a leaf that imports nothing of the package but its protos."""

from __future__ import annotations

import hashlib
import uuid

from google.protobuf import any_pb2, descriptor_pool, message_factory
from google.protobuf.descriptor import FieldDescriptor

from .proto.io.angzarr.v1 import options_pb2, types_pb2

# The fixed namespace for roots derived from a natural key (section 3.1).
ROOT_NAMESPACE = uuid.UUID("d4741b1a-52cd-43cf-add1-3dbb9615510b")

# The fixed namespace for external facts' ids (section 3.3).
FACT_CORRELATION_NAMESPACE = uuid.UUID("e9ef0ae2-6fc6-4c14-b713-ef03971dd867")

_VARINT = 0
_LENGTH_DELIMITED = 2


def natural_root(aggregate: str, key: str) -> uuid.UUID:
    """The root of ``aggregate``'s stream with the natural ``key``."""
    return uuid.uuid5(ROOT_NAMESPACE, f"{aggregate}:{key}")


def message_named(full_name: str):
    """The message descriptor of ``full_name`` in the default pool, or None
    when its module is not imported."""
    try:
        return descriptor_pool.Default().FindMessageTypeByName(full_name)
    except KeyError:
        return None


def id_parts(type_name: str) -> list[FieldDescriptor]:
    """The fields that the fact ``type_name`` marks as the parts of its id
    (``(io.angzarr.v1.id_part)``), by ascending number."""
    message = message_named(type_name)
    if message is None:
        return []
    marked = [
        field
        for field in message.fields
        if field.GetOptions().Extensions[options_pb2.id_part]
    ]
    return sorted(marked, key=lambda field: field.number)


def marked_fact_id(cover: types_pb2.Cover, payload: any_pb2.Any) -> uuid.UUID | None:
    """The id of the external fact ``payload`` for the stream ``cover``, made
    from the parts its type marks: a UUIDv5 of the netstrings of the
    aggregate, the root's text, the type, and each set part's number and
    value. None when none is set, or the cover names no stream: nothing says
    which fact it is."""
    type_name = payload.type_url.rpartition("/")[2]
    parts = id_parts(type_name)
    if not parts or len(cover.root.value) != 16:
        return None
    fact = message_factory.GetMessageClass(parts[0].containing_type)()
    fact.ParseFromString(payload.value)
    held = {field.number for field, _value in fact.ListFields()}
    parts = [part for part in parts if part.number in held]
    if not parts:
        return None
    root = str(uuid.UUID(bytes=cover.root.value))
    name = _netstring(cover.aggregate) + _netstring(root) + _netstring(type_name)
    for part in parts:
        name += _netstring(str(part.number)) + _netstring(_written(fact, part))
    return _uuid5(FACT_CORRELATION_NAMESPACE, name)


def _uuid5(namespace: uuid.UUID, name: bytes) -> uuid.UUID:
    """The UUIDv5 of a ``name`` of bytes, which ``uuid.uuid5`` takes only from
    Python 3.12."""
    digest = hashlib.sha1(namespace.bytes + name, usedforsecurity=False).digest()
    return uuid.UUID(bytes=digest[:16], version=5)


def _netstring(value: str | bytes) -> bytes:
    held = value.encode() if isinstance(value, str) else value
    return b"%d:%s," % (len(held), held)


def _written(fact, part: FieldDescriptor) -> str | bytes:
    """What protobuf writes for ``part`` of ``fact``: a number as its unsigned
    value in decimal, anything else as its bytes."""
    alone = type(fact)()
    if part.message_type is not None:
        getattr(alone, part.name).CopyFrom(getattr(fact, part.name))
    else:
        setattr(alone, part.name, getattr(fact, part.name))
    key, rest = _varint(alone.SerializeToString(deterministic=True))
    wire = key & 7
    if wire == _VARINT:
        return str(_varint(rest)[0])
    if wire == _LENGTH_DELIMITED:
        return _varint(rest)[1]
    return str(int.from_bytes(rest, "little"))


def _varint(written: bytes) -> tuple[int, bytes]:
    """The varint at the front of ``written``, and what follows it."""
    value = 0
    for at, byte in enumerate(written):
        value |= (byte & 0x7F) << (7 * at)
        if not byte & 0x80:
            return value, written[at + 1 :]
    raise ValueError(written)
