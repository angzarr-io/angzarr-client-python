"""The client offers nothing that the contract does not have: a method whose
call no service answers fails only when it is first used, in an application."""

from __future__ import annotations

import pytest

import angzarr_client
from angzarr_client import _pb, builder, client, diagnostic, helpers, router, wrappers
from angzarr_client.error_codes import codes


@pytest.mark.parametrize("cls", [wrappers.EventPage, wrappers.CommandPage])
@pytest.mark.parametrize("name", ["header", "is_deferred"])
def test_pages_expose_no_header_or_deferred_accessor(cls, name):
    assert not hasattr(cls, name)


@pytest.mark.parametrize(
    ("owner", "name"),
    [
        (client.CommandHandlerClient, "handle_async"),
        (client.DomainClient, "execute_async"),
        (client.QueryClient, "get_correlated_events"),
        (builder.CommandBuilder, "execute_async"),
        (builder.QueryBuilder, "by_correlation_id"),
        (builder.QueryBuilder, "edition"),
        (router, "ProcessManagerDispatch"),
        (router.UpcasterDispatch, "split_rule"),
    ],
)
def test_nothing_is_offered_that_no_service_answers(owner, name):
    assert not hasattr(owner, name)


@pytest.mark.parametrize(
    "name", ["idempotency_key", "destination_map", "Compensation", "Destinations"]
)
def test_the_root_offers_no_helper_for_what_no_message_carries(name):
    assert not hasattr(helpers, name)
    assert not hasattr(angzarr_client, name)
    assert name not in angzarr_client.__all__


@pytest.mark.parametrize(
    "name",
    [
        "Notification",
        "RejectionNotification",
        "RevocationResponse",
        "AngzarrDeferredSequence",
        "CascadeErrorMode",
        "CorrelationQuery",
        "Projection",
    ],
)
def test_pb_reexports_no_message_that_the_protos_lack(name):
    assert not hasattr(_pb, name)
    assert name not in _pb.__all__


@pytest.mark.parametrize(
    "name",
    [
        "NOTIFICATION_DECODE_FAILED",
        "REJECTION_NOTIFICATION_DECODE_FAILED",
        "MISSING_DESTINATION_SEQUENCE",
        "UNDO_TARGETS_COMMAND",
    ],
)
def test_no_code_is_kept_for_a_failure_that_cannot_happen(name):
    assert not hasattr(codes, name)
    assert name not in diagnostic.catalog()
