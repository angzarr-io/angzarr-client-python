"""angzarr.diagnostic: an error's text and its English (decisions
14.37, 14.60), and the catalogs it renders from."""

from __future__ import annotations

import re

import pytest

from angzarr import diagnostic
from angzarr.error_codes import codes
from angzarr.proto.io.angzarr.transport.distributed.v1 import (
    reason_args as distributed_args,
)
from angzarr.proto.io.angzarr.transport.distributed.v1 import (
    reasons_pb2 as distributed_reasons,
)
from angzarr.proto.io.angzarr.transport.embedded.v1 import (
    reason_args as embedded_args,
)
from angzarr.proto.io.angzarr.transport.embedded.v1 import (
    reasons_pb2 as embedded_reasons,
)
from angzarr.proto.io.angzarr.v1 import reason_args, reasons_pb2
from angzarr.router import GrpcCode
from angzarr.router import errors as router_errors

_VARIABLE = re.compile(r"\$([A-Za-z][A-Za-z0-9_-]*)")

# Every layer's key enum (decision 14.104): core's, then each transport's.
_ENUMS = (
    reasons_pb2.AngzarrReason,
    embedded_reasons.EmbeddedReason,
    distributed_reasons.DistributedReason,
)

# Every key's args, every package's.
_ARGS = {**reason_args.ARGS, **embedded_args.ARGS, **distributed_args.ARGS}


def _live_keys() -> list[str]:
    return [v.name for e in _ENUMS for v in e.DESCRIPTOR.values if v.number != 0]


def _spec() -> dict[str, str]:
    return {
        key: text
        for path in diagnostic.SPEC_CATALOGS
        for key, text in diagnostic._catalog(path).items()
    }


def _variables(pattern: str) -> set[str]:
    return set(_VARIABLE.findall(pattern))


# --- display: the code then its args, never English --------------------------


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("x", "x"),
        ("", '""'),
        ("a b", '"a b"'),
        ("a=b", '"a=b"'),
        ('a"b', '"a\\"b"'),
        ("a\\b", '"a\\\\b"'),
    ],
)
def test_a_value_is_quoted_only_where_it_would_not_parse_back(value, shown):
    assert diagnostic.quote(value) == shown
    assert diagnostic.display("K", {"v": value}) == f"K v={shown}"


def test_display_is_the_code_alone_without_args():
    assert diagnostic.display("K") == "K"
    assert diagnostic.display("K", {"a": 1, "b": "two"}) == "K a=1 b=two"


# --- parse and render: the subset of Fluent the catalogs use --------------------


def test_parse_reads_messages_over_lines_and_skips_comments():
    text = "# c\n## g\n\nA = one\nB = two { $n ->\n    [one] x\n   *[other] y\n  }\nnot a message\n  indented after it\nC =\n"
    assert diagnostic.parse(text) == {
        "A": "one",
        "B": "two { $n ->\n[one] x\n*[other] y\n}",
        "C": "",
    }


def _render(pattern: str, args: dict) -> str:
    return diagnostic._pattern(pattern, args)


def test_a_placeable_is_its_arg_or_shows_it_missing():
    assert _render("a { $x } b", {"x": 3}) == "a 3 b"
    assert _render("a { $x } b", {}) == "a {$x} b"
    assert _render("no placeables", {"x": 1}) == "no placeables"


@pytest.mark.parametrize(
    ("n", "shown"), [(1, "one run"), (2, "2 runs"), (0, "0 runs"), ("1", "one run")]
)
def test_a_select_picks_one_for_1_else_the_default(n, shown):
    pattern = "{ $n ->\n[one] one run\n*[other] { $n } runs\n}"
    assert _render(pattern, {"n": n}) == shown


def test_a_select_matches_an_exact_key_before_the_default():
    pattern = "{ $r ->\n[bad-root] bad\n*[other] { $r }\n}"
    assert _render(pattern, {"r": "bad-root"}) == "bad"
    assert _render(pattern, {"r": "else"}) == "else"
    assert _render(pattern, {}) == "{$r}"


def test_a_select_ends_each_variant_at_the_next():
    pattern = "{ $k ->\n[a] A\n[b] B\n*[other] O\n}"
    assert [_render(pattern, {"k": k}) for k in ("a", "b", "z")] == ["A", "B", "O"]


def test_the_default_is_the_starred_variant_wherever_it_is():
    pattern = "{ $k ->\n*[other] O\n[one] one\n}"
    assert _render(pattern, {}) == "O"
    assert _render(pattern, {"k": 1}) == "one"


def test_a_select_with_no_match_and_no_default_is_empty():
    assert _render("[{ $k ->\n[a] A\n}]", {"k": "z"}) == "[]"


def test_a_variant_may_hold_an_arrow():
    pattern = "{ $k ->\n[a] a->b\n*[other] c\n}"
    assert _render(pattern, {"k": "a"}) == "a->b"


def test_a_placeable_that_is_no_reference_is_shown_as_written():
    assert _render('a {"lit"} b', {}) == 'a {"lit"} b'
    assert _render("{$x}", {"x": 4}) == "4"
    assert _render("{ $Xx }", {"Xx": 5}) == "5"


def test_a_continuation_with_no_message_above_it_is_skipped():
    assert diagnostic.parse("  stray\nA = one\n") == {"A": "one"}


def test_an_unclosed_placeable_is_refused():
    with pytest.raises(ValueError, match="unclosed placeable: '{ \\$x'"):
        _render("a { $x", {"x": 1})


def test_render_uses_the_catalogs_and_falls_back_to_the_text():
    assert diagnostic.render(
        "EMBEDDED_REASON_PROBE_INPUT", {"component": "c", "kind": "policy"}
    ) == ('the probe\'s input for component "c" is not one a policy handles')
    assert diagnostic.render("COMMAND_PAYLOAD_MISSING") == "command payload not set"
    assert diagnostic.render("NOT_A_CODE", {"a": "b c"}) == 'NOT_A_CODE a="b c"'
    assert diagnostic.render("ANGZARR_REASON_DUPLICATE_COMPONENT") == (
        'component "{$refused}" cannot be registered beside "{$registered}": a router hosts one component, and a runtime one component of a name'
    )


# --- the catalogs ------------------------------------------------------------------


def test_the_spec_catalogs_have_a_message_for_every_live_key_and_no_other():
    assert set(_spec()) == set(_live_keys())
    assert len(_spec()) == len(_live_keys()), "a key in two catalogs"


def test_each_packages_catalog_holds_its_own_keys():
    core, embedded, distributed = (
        set(diagnostic._catalog(path)) for path in diagnostic.SPEC_CATALOGS
    )
    assert core == set(reason_args.ARGS)
    assert embedded == set(embedded_args.ARGS)
    assert distributed == set(distributed_args.ARGS)
    assert "EMBEDDED_REASON_PROBE_INPUT" in embedded
    assert "DISTRIBUTED_REASON_PAYLOAD_UNAVAILABLE" in distributed


def test_every_spec_message_names_only_args_its_key_declares():
    for key, pattern in _spec().items():
        assert _variables(pattern) <= set(_ARGS[key]), key


def test_every_spec_message_renders_with_its_declared_args():
    for key, args in _ARGS.items():
        text = diagnostic.render(key, {a: "2" for a in args})
        assert "{$" not in text and text, key


def _own_codes() -> set[str]:
    values = {v for k, v in vars(codes).items() if k.isupper() and isinstance(v, str)}
    return {v for v in values if v not in _ARGS}


def test_the_client_catalog_holds_every_own_code_and_no_other():
    own = diagnostic._catalog(diagnostic.CLIENT_CATALOG)
    assert set(own) == _own_codes()


def test_the_routers_own_keys_are_the_clients_codes():
    # The router imports no client module, so it writes its own keys itself:
    # one that the catalog spells otherwise would reach a caller as a bare key.
    written = {
        value
        for name, value in vars(router_errors).items()
        if name.isupper() and isinstance(value, str) and value not in _ARGS
    }
    assert {"ANSWER_UNWRITTEN", "UNKNOWN_EDITION", "CALL_NOT_WHOLE"} <= written
    assert {key for key in written if hasattr(codes, key)} <= _own_codes()
    assert {codes.ANSWER_UNWRITTEN, codes.UNKNOWN_EDITION, codes.CALL_NOT_WHOLE} <= (
        written
    )


def test_no_own_code_is_a_framework_key():
    own = diagnostic._catalog(diagnostic.CLIENT_CATALOG)
    assert not set(own) & set(_live_keys())


def test_every_framework_key_code_is_its_enum_values_name():
    framework = {v for k, v in vars(codes).items() if k.isupper() and v in _ARGS}
    assert framework <= set(_live_keys())
    assert codes.ANGZARR_REASON_DUPLICATE_COMPONENT in framework


def test_the_generated_args_are_the_descriptors():
    for key, args in _ARGS.items():
        enum = next(e for e in _ENUMS if key in e.DESCRIPTOR.values_by_name)
        options = enum.DESCRIPTOR.values_by_name[key].GetOptions()
        assert tuple(options.Extensions[reasons_pb2.reason].args) == args
    assert set(_ARGS) == set(_live_keys())
    assert reason_args.EXT_ERR_TXT == "ext_err_txt"


def test_every_key_declares_a_status_or_is_a_readiness_refusal():
    # Decision 14.65: one table per package, generated from the options.
    status = {
        **reason_args.STATUSES,
        **embedded_args.STATUSES,
        **distributed_args.STATUSES,
    }
    assert set(status) == set(_ARGS)
    # Every declared status is a google.rpc.Code the router can carry, never
    # OK, CANCELLED or UNAUTHENTICATED.
    assert {s for s in status.values() if s is not None} <= set(GrpcCode)


# The coordinator's checks of an upcaster sidecar's descriptor (readiness refusals, no status), a busy or
# stopped component (UNAVAILABLE) and a passed deadline (DEADLINE_EXCEEDED,
# which this client raises for its own timeout too). Each must reach the
# client with its number, its args, its status and its English, or a caller
# reading one gets a bare code with nothing to say what it means.
@pytest.mark.parametrize(
    ("number", "key", "args", "status"),
    [
        (
            39,
            "ANGZARR_REASON_UPCASTER_NOT_ITS_COMPONENT",
            ("component", "described_component"),
            None,
        ),
        (
            40,
            "ANGZARR_REASON_UPCAST_FROM_CURRENT_TYPE",
            ("component", "from_type"),
            None,
        ),
        (41, "ANGZARR_REASON_UPCAST_RULE_DUPLICATE", ("component", "from_type"), None),
        (
            42,
            "ANGZARR_REASON_UPCAST_CHAIN_NOT_CURRENT",
            ("component", "from_type", "to_type"),
            None,
        ),
        (
            43,
            "ANGZARR_REASON_COMPONENT_BUSY",
            ("name", "aggregate", "component"),
            GrpcCode.UNAVAILABLE,
        ),
        (
            44,
            "ANGZARR_REASON_COMPONENT_STOPPED",
            ("name", "aggregate", "component"),
            GrpcCode.UNAVAILABLE,
        ),
        (
            45,
            "ANGZARR_REASON_DEADLINE_PASSED",
            ("deadline",),
            GrpcCode.DEADLINE_EXCEEDED,
        ),
    ],
)
def test_the_upcaster_and_component_keys_reach_the_client(number, key, args, status):
    assert reasons_pb2.AngzarrReason.Name(number) == key
    assert reason_args.ARGS[key] == args
    assert reason_args.STATUSES[key] == status
    assert key in _spec(), f"{key} has no English in the spec's catalog"
    filled = {arg: f"<{arg}>" for arg in args}
    text = diagnostic.render(key, filled)
    assert text != diagnostic.display(key, filled), "rendered as its code, not English"
    assert "{$" not in text, text
