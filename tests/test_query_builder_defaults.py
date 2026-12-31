"""A query names no more than its caller did."""

from unittest.mock import Mock

from angzarr_client.builder import QueryBuilder


def test_a_query_without_a_root_leaves_it_and_the_selection_unset() -> None:
    query = QueryBuilder(Mock(), "orders").build()

    assert query.cover.aggregate == "orders"
    assert not query.cover.HasField("root")
    assert query.WhichOneof("selection") is None
