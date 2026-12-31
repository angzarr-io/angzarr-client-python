# angzarr-client (Python)

The home of [Angzarr](https://angzarr.io) for Python:

- **`angzarr_client.router`**: the router, native Python (decision 14.42).
  It hosts one component (an aggregate, a process manager, a policy or a
  projector) on the component contract's messages
  (`io.angzarr.component.v1`) and does only dispatch. It routes by type
  URL, folds the history the coordinator delivers, and runs a command's or
  a fact's handler (Handle, Record), a policy's or a process manager's
  reaction and its refusal callback (React, ReactToRefusal), a projector
  (Project), and an upcaster sidecar's rules (Upcast). Whatever escapes
  business code becomes a key and its args. Admission, upcasting on the
  read and input paths, snapshots, descriptor validation, output checks and
  conflict judgement are the coordinator's. Its complete
  contract is angzarr-project's `features/handler-contract/` tier, which
  the Rust router (`angzarr-router`, the reference) runs too.
- **Coordinator clients**: `CommandHandlerClient`, `QueryClient`,
  `DomainClient` and the `CommandBuilder` / `QueryBuilder` fluent builders,
  for code that talks to a running coordinator.
- **`ComponentHost`**: a gRPC host for the one registered component. It
  serves the component's kind service and `ComponentService`, health and
  readiness, the transport the environment selects, and the application's
  own services.
- **`angzarr_client.testing`**: test helpers (`make_cover`,
  `make_event_book`, `uuid_for`, `ScenarioContext`, and others), imported
  from that module explicitly.

## Installing

Pure Python. Wheels carry the generated framework protos; installing from
git builds the wheel, generating them with grpcio-tools:

```bash
pip install "angzarr-client @ git+https://github.com/angzarr-io/angzarr-client-python@<commit>"
```

## Generating a component

Declare components in proto with the `(io.angzarr.v1.component)`,
`(io.angzarr.v1.command)`, `(io.angzarr.v1.fact)` and
`(io.angzarr.v1.event)` options (see
angzarr-project's `options.proto`), then scaffold the domain's project with
the [angzarr CLI](https://github.com/angzarr-io/angzarr-cli): `angzarr
scaffold python --domain <domain>` writes the domain's logic interface and
its implementation (yours), and regenerates its plain types (`domain.py`),
its dispatch for this package's router (`_gen`), its `ComponentDescriptor`
(`_descriptor.py`) and its child-process entry point (`main.py`). The CLI's
README says what each file holds. `just codegen-check` runs it against this
package.

Implement the stub and host it:

```python
from angzarr_client import ComponentHost, configure_logging
from myapp._version import __version__  # versionator output emit python > myapp/_version.py
from myapp._descriptor import DESCRIPTOR  # the ComponentDescriptor the CLI generated
from myapp._gen.my.v1.thing_aggregate_angzarr import new_thing_aggregate_dispatch
from myapp.logic_impl import ThingLogicImpl

configure_logging()
host = ComponentHost(program_version=__version__)
host.add_aggregate(new_thing_aggregate_dispatch(ThingLogicImpl()), DESCRIPTOR)
# An application's own gRPC service, served and health-reported alongside:
# host.add_service(add_MyQueryServiceServicer_to_server, MyQueryServicer(), "my.v1.MyQueryService")
host.run()   # binds the transport the environment selects; stops on SIGTERM / SIGINT
```

A host serves exactly ONE component (one business process is one
component): `add_policy`, `add_process_manager` or `add_projector` instead
of `add_aggregate`, each with its descriptor. Each kind is served on its
own service: an aggregate on `CommandHandlerService` (Handle, Record), a
policy on `PolicyService` and a process manager on `ProcessManagerService`
(React, ReactToRefusal), a projector on `ProjectorService` (Project).
`start` refuses (`ConfigurationError`) a host with no component
(`ANGZARR_REASON_NO_COMPONENTS_REGISTERED`), a second component
(`ANGZARR_REASON_DUPLICATE_COMPONENT`, details `registered`, `refused`),
a component beside an upcaster (`ANGZARR_REASON_UPCASTER_WITH_COMPONENT`)
and a second start (`HOST_ALREADY_STARTED`). An upcaster is its
component's sidecar, a process of its own (decision 14.39): a host given
only `add_upcaster` serves `UpcasterService`, `ComponentService` and
health (see "An upcaster sidecar" below).

`program_version` is the binary's full build version: every answer of the
hosted component reports it, unless its table carries its own
(`with_program_version`). The host always serves
`ComponentService.Describe`, answered with the descriptor it was given,
unchanged (an upcaster sidecar's, the one it builds from the rules); the
coordinator pulls it and judges it, and the host checks nothing. The transport comes from the environment: `TRANSPORT_TYPE=tcp`
(default; `ANGZARR_BIND_ADDRESS`, else `[::]:$PORT`) or
`TRANSPORT_TYPE=uds` (`$UDS_BASE_PATH/$SERVICE_NAME[-<qualifier>].sock`,
removed on shutdown). Health reports `NOT_SERVING` until the server
listens, and again once shutdown begins; in-flight calls then finish within
the grace period.

A business answer is never an error status (decision 14.124): a command's
typed refusal (one of the messages its `(command)` option `refuses`) is
raised as `Refused(message)` and answered OK in `HandleResponse`'s
`refused` arm. Every other failure travels as its gRPC status with a
`google.rpc.Status` / `ErrorInfo` (reason = the key, metadata = its args)
in `grpc-status-details-bin`. A handler's own bug is `Bug(key, **args)` or
`RetryableBug(key, status, **args)`, both
`ANGZARR_REASON_UNHANDLED_HANDLER_ERROR` caused by the key.

### Writing a component by hand

Everything the CLI generates can be replaced by hand. The dispatch table
is `angzarr_client.router`'s `AggregateDispatch`, `ProcessManagerDispatch`,
`PolicyDispatch` or `ProjectorDispatch`, filled in with its handlers.
Handlers are ordinary synchronous functions, run on the host's worker
pool. `describe` builds the descriptor from the table:

```python
from angzarr_client import ComponentHost, ProcessManagerDeclares, describe
from angzarr_client.router import (
    AggregateDispatch, Emit, PolicyDispatch, ProcessManagerDispatch,
    ProjectorDispatch, Reaction, Rebuilder, Refused, command, fact,
)

# An aggregate: its state, its appliers, its command and fact handlers.
# A handler is (payload, state, ctx); it returns its events (or an Emit
# with a continuation), or raises Refused with one of its typed refusals.
counter = (
    AggregateDispatch("counter", "counter", Rebuilder(CounterState).apply(
        "my.v1.Increased", lambda state, event: ...))
    .on_command("my.v1.IncreaseBy", increase_by)
    .on_fact("my.v1.Imported", imported)
)

# A projector over several source aggregates. Each handler is
# (projection, event, ctx): ctx is the event's PageContext (its cover,
# sequence and whole EventMeta). With no finisher it answers no projection.
totals = (
    ProjectorDispatch("totals", TotalsView)
    .for_aggregates("alpha", "beta")
    .on_event("my.v1.Increased", add_one)
    .finish(lambda view, book: view)
)
host = ComponentHost(program_version=__version__)
host.add_projector(totals, describe(totals, program_version=__version__))

# A policy: its source aggregate per handler, its one output aggregate, and
# what it sends. A handler is (event, ctx) and returns its outputs, each a
# command(root, message) or a fact(root, message); a refused command it sent
# comes back to on_refused.
reserve = (
    PolicyDispatch("reserving", "inventory")
    .on_event("order", "my.v1.OrderPlaced", lambda event, ctx: [command(root, Reserve())])
    .sending("my.v1.Reserve", "my.v1.Unavailable")
    .on_refused(lambda cmd, refusal, ctx: [fact(root, Unavailable())])
)

# A process manager: its own aggregate and state. A handler is
# (event, state, ctx) and returns a Reaction: its own events and its outputs.
# What it reads, what starts an instance and what it sends are its
# descriptor's, given to describe.
fulfil = ProcessManagerDispatch("fulfilment", "fulfilment", Rebuilder(FulfilmentState)).on_event(
    "my.v1.OrderPlaced", lambda event, state, ctx: Reaction(events=[Started()], outputs=[...]))
describe(fulfil, program_version=__version__, declares=ProcessManagerDeclares(
    input_aggregates=["order"], starting_types=[OrderPlaced], sends=[Reserve]))
```

The `ComponentDescriptor` (angzarr-project `types.proto`) is its `name`,
its program version (the message field `rules_version`, as the spec that the
submodule pins names it) and one arm of its `kind`:

| arm | what `describe` fills it with |
|---|---|
| `aggregate` | its aggregate, its state's full name, each command and fact with what its `(command)` or `(fact)` option declares (conflict mode, refusals, emits, root field), and every event it folds or emits, each with its `commutes_with` |
| `process_manager` | its aggregate, its state, the `input_aggregates`, `starting_types` and `sends` given in `declares=`, and the events it folds |
| `policy` | its input aggregates (one per `on_event` source), its output aggregate and what it sends |
| `projector` | its input aggregates (`for_aggregates`), each named: there is no wildcard aggregate (decision 14.53) |

A message's options are read from its descriptor in the default pool (its
generated module must be imported); a type not found there is described by
name alone. The coordinator validates the descriptor and refuses a
component whose descriptor breaks its rules; `describe` and the host do
not check it. A descriptor built any other way (by hand, as a
`types_pb2.ComponentDescriptor`) is served the same way.

### A process manager's rollback

`Compensation` (decision 14.74) pairs each step of a process manager, in
code, with its undo, and builds the rollback from them. Its journal is the
PM's own events, folded into its state.

```python
compensation = (
    Compensation(failed=lambda state, reason: WorkFailed(reason=reason),
                 rolled_back=lambda state: state.failed)
    .step("hold", completed_by=HoldRecorded, undoes=HoldReleased,
          recorded=lambda state: HoldRecorded(hold_id=state.hold_id) if state.hold_id else None,
          undo=lambda done: fact(holder_root, HoldReleased(hold_id=done.hold_id)))
)
```

`step(name, completed_by=, undoes=, recorded=, undo=)` registers a step:
`recorded(state)` reads the event that recorded it done (or None while it
is not), and `undo(event)` builds the output that sends its undo. An undo
is a fact of the step's destination (decision 14.83), so it is never
refused: a step whose `undoes` is declared a command is refused at
registration (`UndoTargetsCommand`, code `UNDO_TARGETS_COMMAND`, details
`step`, `command`). `rollback(state, reason)` answers a `Reaction` of the
failed event and each completed step's undo, newest first, from React or
ReactToRefusal alike. `reply(state, reply)` answers the reply event, and
once rolled back, its undo.

`AggregateDispatch.check_step_idempotent(state, ctx, step)` is a test
helper (decision 14.104): it runs a step, folds its events into a copy of
the state, and runs it again there. It raises `NotIdempotent` when the
second run emits anything or continues.

### An upcaster sidecar

An upcaster brings stored events, and commands or facts sent in an old
shape, to their current shape (angzarr-project's
`docs/design/upcasting.md`). It is part of its component, served by a
process of its own, and only that component's coordinator calls it.
`UpcasterDispatch` (`angzarr_client.router`) holds its rules, each
registered with the fully-qualified type it takes and the types it may
produce:

```python
from angzarr_client import ComponentHost
from angzarr_client.router import UpcasterDispatch

upcaster = (
    UpcasterDispatch("counter-upcaster", "counter")
    .rule("my.v1.Increased", ["my.v2.Increased"], lambda old: v2_from(old))
    .split_rule("my.v1.Batch", ["my.v2.Increased"], lambda old: parts_of(old))
)
host = ComponentHost(program_version=__version__)
host.add_upcaster(upcaster, "Counter")   # the name of the component it is part of
host.run()
```

A rule is handed the old payload (an `Any`) and answers the new one (an
`Any`, or a message, packed). A payload goes through every rule its type
reaches, each rule at most once, and is answered as is when none applies;
a split rule answers one stored event's parts, in order (decision
14.123). The answer is keyed by each page's sequence (with its part), or
`no_sequence` for a lone command or fact payload, which cannot split. A
rule that fails, a split into no parts and a split of a lone payload are
rule bugs: `ANGZARR_REASON_UNHANDLED_HANDLER_ERROR`, caused by the rule's
source type.

The sidecar's `ComponentService.Describe` answers the descriptor's
upcaster arm (decision 14.155), which the host builds when it starts from
the rules registered by then (`UpcasterDispatch.descriptor`): the
component's name, the host's `program_version`, the aggregate and each
rule's `from_type` and `to_types`. The coordinator checks it against its
component and calls the sidecar only for payloads a rule takes.

### As a child of an in-app runtime

angzarr-embedded (the Rust runtime that runs inside an application)
launches a Python component as a child process and calls it over gRPC on a
Unix socket. The child calls `run_child(host)` (`angzarr_client.child`)
instead of `host.run()`. The launch protocol is angzarr-project's
`docs/design/child-protocol.md`, the same for every language; this package
runs its scenarios, `parity/client/child.feature`, against `run_child`.

- The socket is `$ANGZARR_SOCKET`, made absolute. A child given none
  (`CHILD_SOCKET_UNSET`) or one that is not UTF-8 (`CHILD_SOCKET_NOT_UTF8`)
  binds nothing and fails to start.
- Readiness is health: the parent checks `grpc.health.v1` for the overall
  server at the socket until it answers SERVING, then calls
  `ComponentService.Describe` and the component's kind service.
- Stdout carries no protocol: logs and stray prints go to stderr.
- The child serves until stdin reaches end of file or it gets SIGTERM or
  SIGINT, then stops gracefully and removes the socket.

## Coordinator clients

```python
from angzarr_client import DomainClient

client = DomainClient.connect("localhost:1310")
result = (
    client.command_handler
    .command("my-aggregate", root)
    .with_command("/my.v1.DoSomething", do_something)
    .with_expected_sequence(seen_next_sequence)   # optional
    .execute()
)
if result.WhichOneof("answer") == "refused":
    ...  # result.refused: the typed refusal, packed
events = client.query.query("my-aggregate", root).get_event_book()
workflow = client.get_correlated_events(correlation_id)
streams = client.list_streams("my-aggregate")   # one Cover per stream
accepted = client.record(reference_book)        # a fact: always accepted
```

A command is sent in one of three modes, named after the coordinator RPCs:
`execute_async()` / `handle_async()` (HandleAsync: returns once accepted,
answers nothing), `execute()` / `handle()` (Handle: a `CommandResult`,
`accepted` with the events, or `refused` with the typed refusal) and
`execute_sync()` / `handle_sync()` (HandleSync: as Handle, and the
projections of the synchronous projectors named). A fact is recorded with
`record()` (Record: `Accepted`) or `record_sync()` (RecordSync: as Record,
and the projections). A stale expected sequence fails with an error whose
`is_aborted()` is true. Every call takes a `timeout` in seconds; a call
it ends fails DEADLINE_EXCEEDED `ANGZARR_REASON_DEADLINE_PASSED`, its
`deadline` the instant the timeout fell (RFC 3339, UTC), as a server's
cut at the caller's deadline does (decision 14.156). `list_streams(aggregate=None)` lists every
stream, or one aggregate's; a caller not allowed to list is refused
PERMISSION_DENIED, never answered an empty list.

Type URLs are `"/"` + the message's fully-qualified name (`TYPE_URL_PREFIX`);
any prefix is accepted on input, matching by the name after the last `/`.
`compute_root(domain, key)` derives an aggregate root as
`uuid5(ANGZARR_ROOT_NAMESPACE, f"{domain}:{key}")`, refusing a domain that
contains `:`.

## Development

Submodule: `angzarr-project` (the spec: protos, feature files and the
router tier's fixtures).

| recipe | does |
|---|---|
| `just proto` | generate the framework protos into `angzarr_client/proto/` (grpcio-tools; `scripts/proto_build.py`) |
| `just build` | sdist + pure-Python wheel (the wheel build runs `just proto`'s code), then install the wheel in a clean environment and check it loads |
| `just cli` | install the angzarr CLI at the pinned `CLI_REV` into `.tools/` with cargo (`ANGZARR_CLI=<binary>` uses another build) |
| `just contract-gen` | generate the handler-contract tier's fixture messages into `tests/router/gen/` |
| `just test` | `proto` and `contract-gen`, then unit, router (handler-contract tier) and client-feature tests |
| `just codegen-check` | scaffold angzarr-project's example Python domain (the player) with the CLI and check its dispatch imports, its host registers it and its descriptor loads |
| `just ci` | format check + lint + `test` + `codegen-check` (what CI runs) |
| `just clean` | remove generated protos and rendered code |

Tests:

- `tests/router/` — angzarr-project's `features/handler-contract/` tier,
  the router's complete contract, run in place against the router over the
  tier's fixtures (one step module per feature, business code in
  `contract.py`), the router's unit tests and the host's.
- `tests/client/` — angzarr-project's `features/client` client-surface tier and
  `parity/client` against the coordinator clients and a test backend.
- `tests/test_*.py` — unit tests.

## License

Licensed under either of Apache License 2.0 or BSD 3-Clause, at your option.
