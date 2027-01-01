# angzarr (Python)

The home of [Angzarr](https://angzarr.io) for Python:

- **`angzarr.router`**: the router, native Python (decision 14.42).
  It hosts one component (an aggregate, a policy, a projector or a reactor) on the
  component contract's messages (`io.angzarr.component.v1`) and does only
  dispatch. It routes by type URL, folds the history the coordinator
  delivers, and runs a command's or a fact's handler (Handle, Record), a
  policy's reaction and its refusal callback (React, HandleRefusal), a
  projector (Project), a reactor's verdict and act (Verdict, React,
  HandleRefusal), and an upcaster sidecar's rules (Upcast). Whatever escapes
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
- **`angzarr.testing`**: test helpers (`make_cover`,
  `make_event_book`, `uuid_for`, `ScenarioContext`, and others), imported
  from that module explicitly.

## Installing

Pure Python. Wheels carry the generated framework protos; installing from
git builds the wheel, generating them with grpcio-tools:

```bash
pip install "angzarr @ git+https://github.com/angzarr-io/angzarr-client-python@<commit>"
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
from angzarr import ComponentHost, configure_logging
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

The library logs through Python's `logging`, under its modules' names
(`angzarr.host`, ...): each line is a stable key, everything variable a field in
`extra`, whose names have dots (`angzarr.message.type`). It configures nothing
itself: without a setup Python prints warnings and errors to stderr, as the bare
key. `configure_logging()` writes each line from info on, yours too, to stdout
as a JSON object. To send them elsewhere, give the root logger another handler
instead:

```python
root = logging.getLogger()
root.setLevel(logging.INFO)
# Your own, any `logging.Handler`:
root.addHandler(my_handler)
# OpenTelemetry's, each field an attribute, `provider` a LoggerProvider
# (opentelemetry.instrumentation.logging.handler):
root.addHandler(LoggingHandler(logger_provider=provider))
# structlog's formatter, on any handler:
my_handler.setFormatter(structlog.stdlib.ProcessorFormatter(
    processor=structlog.dev.ConsoleRenderer(), foreign_pre_chain=[structlog.stdlib.ExtraAdder()]))
```

A host serves exactly ONE component (one business process is one
component): `add_policy`, `add_projector` or `add_reactor` instead of `add_aggregate`,
each with its descriptor. Each kind is served on its own service: an
aggregate on `CommandHandlerService` (Handle, Record), a policy on
`PolicyService` (React, HandleRefusal), a projector on `ProjectorService`
(Project), a reactor on `ReactorService` (Verdict, React, HandleRefusal). A stream's state, events and input come in pieces, of any size; a
policy, a projector and an upcaster answer each event before the next is sent.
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
removed on shutdown). Health is asked under `angzarr-readiness`, which
reports `NOT_SERVING` until the server listens, and again once shutdown begins
(so do the overall server and each service), and under `angzarr-liveness`,
`SERVING` until the in-flight calls have finished within the grace period. A
coordinator may ping the host every 30 seconds or less often.

A business answer is never an error status (decision 14.124): a command's
typed refusal (one of the messages its `(command)` option `refuses`) is
raised as `Refused(message)` and answered OK in `HandleResponse`'s
`refused` arm. Every other failure travels as its gRPC status with a
`google.rpc.Status` in `grpc-status-details-bin`: an `ErrorInfo` (reason = the
key, metadata = its args) and the same as an `io.angzarr.v1.DiagnosticList`,
its args typed. A crash is UNAVAILABLE, and so is a
handler's `sys.exit()`: the process serves on. A command or fact whose `(root)` field
names another stream than it was sent to is refused
(`ANGZARR_REASON_NOT_ITS_STREAM`). A handler's own bug is `Bug(key, **args)` or
`RetryableBug(key, status, **args)`, its status a `RetryableStatus`, both
`ANGZARR_REASON_UNHANDLED_HANDLER_ERROR` caused by the key.

### Writing a component by hand

Everything the CLI generates can be replaced by hand. The dispatch table
is `angzarr.router`'s `AggregateDispatch`, `PolicyDispatch`,
`ProjectorDispatch` or `ReactorDispatch`, filled in with its handlers.
Times are `datetime` in UTC and `timedelta`, with microseconds: a context's
`recorded_at` is one, and `to_timestamp`, `from_timestamp`, `to_duration` and
`from_duration` (`angzarr.router`) take them to and from a message. A `datetime`
without its zone is refused (`TIME_WITHOUT_ZONE`), and so is a time outside the
years 1 to 9999 in UTC (`TIME_OUT_OF_RANGE`), by the clients too.
Handlers are ordinary synchronous functions, each run on a thread of the host's
worker pool, so several run side by side. A projector's fold and finisher and a
reactor's functions may be `async def`: all of those share one event loop, where
one that blocks holds the rest. Any other `async def`, which nothing would
await, is refused where it is registered (`FUNCTION_ASYNC`, naming it), and so is a fold or an applier that
`yield`s (`FUNCTION_YIELDS`). `describe` builds the descriptor from the table:

```python
from angzarr import ComponentHost, describe
from angzarr.router import (
    AggregateDispatch, Emit, PolicyDispatch, ProjectorDispatch, Rebuilder,
    Refused, command, fact,
)

# An aggregate: its state (Rebuilder() for one that keeps none), its
# appliers, its command and fact handlers.
# A handler is (payload, state, ctx); it returns its events (or an Emit
# with a continuation), or raises Refused with one of its typed refusals.
counter = (
    AggregateDispatch("counter", "counter", Rebuilder(CounterState).apply(
        "my.v1.Increased", lambda state, event: ...))
    .on_command("my.v1.IncreaseBy", increase_by)
    .on_fact("my.v1.Imported", imported)
)

# A projector over several source aggregates. Each handler is
# (view, event, ctx): ctx is the event's ProjectionContext (source_root, the
# stream it is from; sequence, its number there; recorded_at; correlation_id;
# meta, its whole EventMeta). The view is made anew for each event; finish answers
# the messages to publish of it, and without one nothing is published.
totals = (
    ProjectorDispatch("totals", TotalsView)
    .for_aggregates("alpha", "beta")
    .on_event("my.v1.Increased", add_one)
    .finish(lambda view, book: view)
)
host = ComponentHost(program_version=__version__)
host.add_projector(totals, describe(totals, program_version=__version__))

# A policy: its source aggregate per handler, and what it sends. A handler
# is (event, ctx), ctx a PolicyContext: as a projector's, without the sequence,
# which is angzarr's to order by and no business data. It returns its outputs, each a command(root, message) or a
# fact(root, message). A command of its that is refused comes back to
# on_refused, with the event that led to it (ctx.event); it answers one fact,
# for the stream of that event, or None.
reserve = (
    PolicyDispatch("reserving")
    .on_event("order", "my.v1.OrderPlaced", lambda event, ctx: [command(root, Reserve())])
    .sending("my.v1.Reserve", "my.v1.RecordUnavailable")
    .on_refused(lambda cmd, refusal, ctx: RecordUnavailable())
)
```

A reactor acts outside, and reports what it found with the outputs of a policy.
Before each act its verdict is asked, with the same arguments: `Deliver()` to
act, or `Skip(outputs)` where the act was done already, with what it would have
answered. A table with an act that has none is refused (`VERDICT_MISSING`), but for
the delete and the end of a stream, and in a reactor declared
`ReactorDispatch(name, idempotent=True)`, which has none (one given is refused, `VERDICT_NEVER_ASKED`):

```python
from angzarr.router import Deliver, ReactorDispatch, Skip

def won_verdict(event, ctx):              # ctx: a ReactorContext, a policy's with key and event
    return Skip() if booked(ctx.key) else Deliver()

def won(event, ctx):
    book(ctx.key, ctx.recorded_at)        # the key is the same each time this event comes

scorebook = ReactorDispatch("scorebook").on_event("game", "my.v1.GameWon", won, won_verdict)
```

`on_refused(act, verdict)` takes both for the refusal of a command it sent, each
`(command, refusal, ctx)`; the act, and a `Skip`, answer one fact's message or
none. It goes to the stream that led to the command, so `fact(root, message)`,
which names one, is refused (`COMPENSATION_NO_FACT`), as in a policy.

A policy sets an alarm for a stream with `alarm(ctx.source_root, "turn", at)` and
cancels it with `cancel_alarm(ctx.source_root, "turn")`, among its outputs; it
declares the scheduler's commands it uses,
`.sending("io.angzarr.scheduler.v1.ArmAlarm", "io.angzarr.scheduler.v1.CancelAlarm")`.
`at` is a `datetime` with its zone; one without is refused
(`TIME_WITHOUT_ZONE`). Once it is reached, the stream's aggregate is sent the
fact `io.angzarr.scheduler.v1.RecordAlarm`.

An aggregate ends a stream by answering `end_stream()` last:
`return [Retired(), end_stream()]`.

A policy, a projector and a reactor are also handed the delete of a stream
(`io.angzarr.v1.StreamDeleted`) and its end (`io.angzarr.v1.StreamEnded`), each
registered under its name as any event's handler is. One with no handler for it,
or with one that raises `NotImplementedError`, fails on it (UNIMPLEMENTED
`ANSWER_UNWRITTEN`): the stream waits until the answer is written. To do nothing
is an answer.

The `ComponentDescriptor` (angzarr-project `types.proto`) is its `name`,
its `program_version` and one arm of its `kind`:

| arm | what `describe` fills it with |
|---|---|
| `aggregate` | its aggregate, its state's full name (unset for one that keeps none), each command with its conflict mode, its refusals and the events it emits, each fact with the events it emits, and every event those commands and facts emit, each with its `commutes_with` |
| `policy` | its input aggregates (one per `on_event` source), what it sends, and which of that are facts any aggregate may take (`shared_facts`) |
| `projector` | its input aggregates (`for_aggregates`), each named: there is no wildcard aggregate (decision 14.53) |
| `reactor` | as a policy's, and whether it is declared `idempotent` |

A message's options are read from its descriptor in the default pool (its
generated module must be imported); a type not found there is described by
name alone. What an aggregate records for a fact that any aggregate may take
stands in the message that declares the aggregate: `describe(...,
declared_by=)` takes that class. The coordinator validates the descriptor and refuses a
component whose descriptor breaks its rules; `describe` and the host do
not check it. A descriptor built any other way (by hand, as a
`types_pb2.ComponentDescriptor`) is served the same way.

### Testing a step

`AggregateDispatch.check_step_idempotent(state, ctx, step)` is a test
helper (decision 14.104): it runs a step, folds its events into a copy of
the state, and runs it again there. It raises `NotIdempotent` when the
second run emits anything or continues.

### An upcaster sidecar

An upcaster brings stored events, and commands or facts sent in an old
shape, to their current shape (angzarr-project's
`docs/design/upcasting.md`). It is part of its component, served by a
process of its own, and only that component's coordinator calls it.
`UpcasterDispatch` (`angzarr.router`) holds its rules, each
registered with the fully-qualified type it takes and the one it produces:

```python
from angzarr import ComponentHost
from angzarr.router import UpcasterDispatch

upcaster = (
    UpcasterDispatch("counter-upcaster", "counter")
    .rule("my.v1.Increased", "my.v2.Increased", lambda old: v2_from(old))
)
host = ComponentHost(program_version=__version__)
host.add_upcaster(upcaster, "Counter")   # the name of the component it is part of
host.run()
```

A rule is handed the old payload (an `Any`) and answers the new one (an
`Any`, or a message, packed). A payload goes through every rule its type
reaches, each rule at most once, and is answered as is when none applies. The
answer is keyed by the event's sequence, or `no_sequence` for a lone command or
fact payload. A rule that fails is answered as any handler that does:
`ANGZARR_REASON_UNHANDLED_HANDLER_ERROR`, caused by the key it raised, or a
crash.

The sidecar's `ComponentService.Describe` answers the descriptor's
upcaster arm (decision 14.155), which the host builds when it starts from
the rules registered by then (`UpcasterDispatch.descriptor`): the
component's name, the host's `program_version` and each rule's `from_type` and
`to_type`. The coordinator checks it against its
component and calls the sidecar only for payloads a rule takes.

### As a child of an in-app runtime

angzarr-embedded (the Rust runtime that runs inside an application)
launches a Python component as a child process and calls it over gRPC on a
Unix socket. The child calls `run_child(host)` (`angzarr.child`)
instead of `host.run()`. The launch protocol is angzarr-project's
`docs/design/child-protocol.md`, the same for every language; this package
runs its scenarios, `parity/client/child.feature`, against `run_child`.

- The socket is `$ANGZARR_SOCKET`, made absolute. A child given none
  (`CHILD_SOCKET_UNSET`) or one that is not UTF-8 (`CHILD_SOCKET_NOT_UTF8`)
  binds nothing and fails to start.
- Readiness is health: the parent checks `grpc.health.v1` for
  `angzarr-readiness` at the socket until it answers SERVING, then calls
  `ComponentService.Describe` and the component's kind service.
- Stdout carries no protocol: logs and stray prints go to stderr.
- The child serves until stdin reaches end of file or it gets SIGTERM or
  SIGINT, then stops gracefully and removes the socket. The stop has a limit,
  the grace and a second to write out logs and prints: a handler that outlives
  the grace, or output that nobody reads, ends with the process, whose status is
  0. `run_child` (and `ComponentHost.run`) then does not return, so nothing after
  it runs, `atexit` functions included.

## Coordinator clients

```python
from angzarr import DomainClient

client = DomainClient.connect("localhost:1310")
result = (
    client.command_handler
    .command("my-aggregate", root)
    .with_id(command_id)                          # required: the caller's own
    .with_command("/my.v1.DoSomething", do_something)
    .with_expected_sequence(seen_next_sequence)   # optional
    .execute()
)
if result.WhichOneof("answer") == "refused":
    ...  # result.refused: the typed refusal, packed
events = client.query.query("my-aggregate", root).get_event_book()
streams = client.list_streams("my-aggregate")   # each stream's Cover and last sequence
accepted = client.record(reference_book)        # a fact: always accepted
```

`execute()` / `handle()` (Handle) answers a `CommandResult`: `accepted` with
the events, or `refused` with the typed refusal. `execute_sync()` /
`handle_sync()` (HandleSync) also waits for the event handlers named in
`handlers` and answers each one's result. A fact is recorded with `record()`
(Record: `Accepted`) or `record_sync()` (RecordSync: as Record, with the results
of the `handlers` named).

A command sent again under the same id is handled once, so its id is the
caller's: one built without is refused (`COMMAND_ID_MISSING`). A fact is known
by its source's id (`FactOrigin.external_id`), by its `fact_id`, or by the
fields that its type marks `(id_part)`, from which the client makes the
`fact_id`; one that nothing identifies is refused before it is sent
(`FACT_ID_MISSING`).

A stale expected sequence fails with an error whose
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
| `just proto` | generate the framework protos into `angzarr/proto/` (grpcio-tools; `scripts/proto_build.py`) |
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
- `tests/router/test_probe.py` — `angzarr probe` of a component of each kind. It
  needs an angzarr program: `ANGZARR_PROGRAM`, or `build/angzarr`; without one it
  is skipped, saying so. The repository of `angzarr` runs it weekly with its own.

## License

Licensed under either of Apache License 2.0 or BSD 3-Clause, at your option.
