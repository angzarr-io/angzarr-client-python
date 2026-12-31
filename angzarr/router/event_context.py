"""What a policy and a projector are handed beside an event: whose it is, when
and by what it was recorded. A policy is not handed the event's sequence, which
is control and no data of the business's; a projector is, to write it beside its
row and so take an event in once."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from .._times import EPOCH
from ..proto.io.angzarr.v1 import types_pb2
from .calls import field_of, plain
from .context import PageContext
from .times import to_timestamp

if TYPE_CHECKING:
    from typing import Self

#: The UUID of what has none.
NO_UUID = UUID(int=0)


@dataclass(frozen=True)
class StreamRoot:
    """A stream: its aggregate and its root. As text it is the root's UUID."""

    aggregate: str = ""
    uuid: UUID = NO_UUID

    @classmethod
    def of(cls, cover: types_pb2.Cover | None) -> StreamRoot:
        """The stream ``cover`` addresses; its root is the nil UUID when it
        names none."""
        if cover is None:
            return cls()
        return cls(cover.aggregate, uuid_of(field_of(cover, "root")) or NO_UUID)

    def cover(self) -> types_pb2.Cover:
        """The cover that addresses it."""
        return types_pb2.Cover(
            aggregate=self.aggregate, root=types_pb2.UUID(value=self.uuid.bytes)
        )

    def __str__(self) -> str:
        return str(self.uuid)


def uuid_of(held: types_pb2.UUID | None) -> UUID | None:
    """The UUID ``held`` carries; None when it is unset or none."""
    if held is None or len(held.value) != 16:
        return None
    return UUID(bytes=held.value)


@dataclass(frozen=True, kw_only=True)
class _EventContext:
    source_root: StreamRoot = StreamRoot()
    recorded_at: datetime = EPOCH
    correlation_id: UUID | None = None
    meta: types_pb2.EventMeta | None = None

    def __post_init__(self) -> None:
        to_timestamp(self.recorded_at)

    @classmethod
    def of(cls, page: PageContext, **more) -> Self:
        """The context of the event at ``page``, and ``more`` of its fields."""
        meta = page.meta
        correlation = None if meta is None else field_of(meta, "correlation_id")
        return cls(
            source_root=StreamRoot.of(page.cover),
            recorded_at=page.recorded_at,
            correlation_id=uuid_of(correlation),
            meta=meta,
            **more,
        )


@dataclass(frozen=True, kw_only=True)
class PolicyContext(_EventContext):
    """What a policy's function reads beside the event: the stream it was
    recorded on (``source_root``), when (``recorded_at``), its correlation, and
    its whole metadata (``meta``), None when it carries none."""


@dataclass(frozen=True, kw_only=True)
class ProjectionContext(_EventContext):
    """What a projector's fold reads beside the event: as
    :class:`PolicyContext`, and ``sequence``, the event's place in its
    stream."""

    sequence: int = 0

    @classmethod
    def of(cls, page: PageContext, **more) -> Self:
        return super().of(page, sequence=plain(page.sequence), **more)
