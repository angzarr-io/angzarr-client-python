"""No speculative projection.

Why it exists: what-if execution is an edition, never a speculative RPC, so
the router offers none. A projector dispatch is always live: it takes no
speculative option, and its page context carries no speculative flag.
"""

from __future__ import annotations

import dataclasses

import pytest
from google.protobuf import wrappers_pb2

from angzarr_client.proto.io.angzarr.component.v1 import projector_pb2
from angzarr_client.proto.io.angzarr.v1 import types_pb2
from angzarr_client.router import PageContext, ProjectorDispatch, Router, pack


def _projector(writes: list[int]) -> ProjectorDispatch:
    def fold(projection, event, _ctx):
        projection.value += wrappers_pb2.Int64Value.FromString(event.value).value
        writes.append(projection.value)

    return (
        ProjectorDispatch("counting-projector", wrappers_pb2.Int64Value)
        .for_aggregates("source")
        .on_event("google.protobuf.Int64Value", fold)
        .finish(lambda projection, _book: projection)
    )


def _run(*values: int) -> projector_pb2.ProjectRequest:
    book = types_pb2.EventBook(cover=types_pb2.Cover(aggregate="source"))
    for sequence, value in enumerate(values):
        book.pages.add(
            event=pack(wrappers_pb2.Int64Value(value=value)),
            sequence=types_pb2.Sequence(sequence=sequence),
        )
    return projector_pb2.ProjectRequest(events=book)


def test_page_context_carries_no_speculative_flag():
    assert "speculative" not in {f.name for f in dataclasses.fields(PageContext)}


def test_projector_dispatch_takes_no_speculative_option():
    writes: list[int] = []
    with Router() as router:
        router.register_projector(_projector(writes))
        with pytest.raises(TypeError):
            router.dispatch_project(_run(2), speculative=True)
        answer = router.dispatch_project(_run(2, 3))
    assert answer.projection == pack(wrappers_pb2.Int64Value(value=5))
    assert writes == [2, 5]
