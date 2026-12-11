"""A projector's dispatch on ``ProjectorService.Project``, against the Rust
router's behaviour (angzarr-router ``projector.rs``), the reference.

Why these tests exist: the coordinator stores the answer's projection as the
projector's output and marks the run on the answer. A projector with no
finisher answers NO projection, as Rust's does; answering its folded state
packed would hand the coordinator an output the projector never produced.
"""

from __future__ import annotations

from angzarr_client.proto.io.angzarr.component.v1 import projector_pb2 as cpb
from angzarr_client.proto.io.angzarr.v1 import types_pb2
from angzarr_client.router import ProjectorDispatch, pack
from tests.router.gen import counter_pb2


def _run(count: int) -> cpb.ProjectRequest:
    book = types_pb2.EventBook(cover=types_pb2.Cover(aggregate="counter"))
    for sequence in range(count):
        book.pages.append(
            types_pb2.EventPage(
                event=pack(counter_pb2.Increased()),
                sequence=types_pb2.Sequence(sequence=sequence),
            )
        )
    return cpb.ProjectRequest(events=book)


def _increased(projection, _event, _ctx):
    projection.count += 1


def _totals() -> ProjectorDispatch:
    return (
        ProjectorDispatch("CounterProjector", counter_pb2.CounterProjectorState)
        .for_aggregates("counter")
        .on_event("test.counter.Increased", _increased)
    )


def test_a_projector_without_a_finisher_answers_no_projection():
    answer = _totals().project(_run(3))
    assert not answer.HasField("projection")


def test_a_finisher_answers_the_folded_projection_it_packs():
    folded = []

    def finish(projection, _book):
        folded.append(projection.count)
        return projection

    answer = _totals().finish(finish).project(_run(3))
    assert folded == [3]
    state = counter_pb2.CounterProjectorState.FromString(answer.projection.value)
    assert state.count == 3
