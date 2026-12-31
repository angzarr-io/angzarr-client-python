"""Messages whose protos set the options that the spec's fixtures do not: which
field names the stream (``root``), which fields say which fact it is
(``id_part``), a conflict mode, and events that commute. Built at run time in
the default descriptor pool, as a generated module's import would add them.
"""

from __future__ import annotations

from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

from angzarr_client.proto.io.angzarr.v1 import options_pb2

_FILE = "shop/v1/marked.proto"
_Field = descriptor_pb2.FieldDescriptorProto


def _message(file, name: str):
    return file.message_type.add(name=name)


def _field(message, name: str, number: int, kind: int, type_name: str = ""):
    field = message.field.add(
        name=name, number=number, type=kind, label=_Field.LABEL_OPTIONAL
    )
    if type_name:
        field.type_name = type_name
    return field


def _naming(message, word: str, *types: str) -> None:
    """Nest ``word`` (Emits, Refuses, CommutesWith) in ``message``, a field for
    each of ``types``."""
    nested = message.nested_type.add(name=word)
    for number, full_name in enumerate(types, 1):
        _field(nested, f"f{number}", number, _Field.TYPE_MESSAGE, f".{full_name}")


def _build() -> descriptor_pb2.FileDescriptorProto:
    file = descriptor_pb2.FileDescriptorProto(
        name=_FILE,
        package="shop.v1",
        syntax="proto3",
        dependency=["io/angzarr/v1/options.proto", "io/angzarr/v1/types.proto"],
    )
    for event in ("PriceSeen", "ShipmentDispatched", "ItemAdded"):
        _message(file, event)
    # One of a pair says it: PriceSeen commutes with ItemAdded.
    _naming(file.message_type[0], "CommutesWith", "shop.v1.ItemAdded")

    add = _message(file, "AddItem")
    add.options.Extensions[options_pb2.command].conflict = (
        options_pb2.CONFLICT_MODE_COMMUTATIVE
    )
    _naming(add, "Emits", "shop.v1.ItemAdded")
    order = _field(add, "order", 1, _Field.TYPE_MESSAGE, ".io.angzarr.v1.UUID")
    order.options.Extensions[options_pb2.root] = True

    seen = _message(file, "RecordPriceSeen")
    seen.options.Extensions[options_pb2.fact].SetInParent()
    _naming(seen, "Emits", "shop.v1.PriceSeen")
    # Declared out of their numbers' order, which the id goes by.
    parts = [
        _field(seen, "day", 2, _Field.TYPE_INT64),
        _field(seen, "shop", 1, _Field.TYPE_STRING),
        _field(seen, "change", 4, _Field.TYPE_SINT32),
        _field(seen, "at", 5, _Field.TYPE_FIXED64),
        _field(seen, "ratio", 6, _Field.TYPE_FLOAT),
        _field(seen, "seller", 7, _Field.TYPE_MESSAGE, ".io.angzarr.v1.UUID"),
    ]
    for part in parts:
        part.options.Extensions[options_pb2.id_part] = True
    _field(seen, "cents", 3, _Field.TYPE_INT64)

    dispatched = _message(file, "RecordShipmentDispatch")
    dispatched.options.Extensions[options_pb2.fact].SetInParent()
    _naming(dispatched, "Emits", "shop.v1.ShipmentDispatched")
    shipment = _field(dispatched, "shipment", 1, _Field.TYPE_STRING)
    shipment.options.Extensions[options_pb2.root] = True

    # A fact that any aggregate may take has no Emits: the aggregate says what
    # it records for it, in a message of the fact's name.
    _message(file, "RecordClosing").options.Extensions[options_pb2.fact].SetInParent()
    shop = _message(file, "Shop")
    shop.nested_type.add(name="RecordClosing").nested_type.add(name="Emits")
    closing = shop.nested_type[0].nested_type[0]
    _field(closing, "closed", 1, _Field.TYPE_MESSAGE, ".shop.v1.ItemAdded")
    return file


def _class(name: str):
    pool = descriptor_pool.Default()
    try:
        pool.FindFileByName(_FILE)
    except KeyError:
        pool.Add(_build())
    message = pool.FindMessageTypeByName(f"shop.v1.{name}")
    return message_factory.GetMessageClass(message)


AddItem = _class("AddItem")
ItemAdded = _class("ItemAdded")
PriceSeen = _class("PriceSeen")
RecordClosing = _class("RecordClosing")
RecordPriceSeen = _class("RecordPriceSeen")
RecordShipmentDispatch = _class("RecordShipmentDispatch")
ShipmentDispatched = _class("ShipmentDispatched")
Shop = _class("Shop")
