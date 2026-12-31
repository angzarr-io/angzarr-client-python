# tests/client — Python step defs for unit-client tier

Runs the scenarios of
[`angzarr-project/features/client/`](../../angzarr-project/features/client/) and
[`angzarr-project/parity/client/`](../../angzarr-project/parity/client/) with
pytest-bdd, which reads both from the submodule (`bdd_features_base_dir` in
`pyproject.toml`): no copies.

- `steps/test_*.py`: one per feature file, each starting with `scenarios(...)`.
- `steps/_fakes.py`: the test backend, an in-process coordinator, and the
  recording stub; `steps/_grpc_backend.py`: a real server, for the connection
  scenarios; `child_order.py`: the child of the child-process scenarios.
- `conftest.py`: `DIVERGENCES`, where Python does something other than the
  scenario says.

A scenario that does not run is in `PARKED` (`tests/conftest.py`) with its
reason, a strict xfail. The spec's own `@parked` parks nothing here.

A new scenario is added in angzarr-project first; its steps are written here
when the submodule moves to it.
