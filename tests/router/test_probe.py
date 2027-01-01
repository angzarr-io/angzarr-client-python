"""angzarr's own probe of a component written with this package.

Why it exists: every other test here reads the contract as this package reads
it. ``angzarr probe`` is the host's side: it launches the child, waits for its
readiness, checks its description against the host's config, hands it an input
over the wire and stops it. A child that names its health otherwise, or streams
its answers otherwise, passes this package's own tests and is refused there.

The program is the one named by ANGZARR_PROGRAM, or ``build/angzarr``; a machine
without it cannot run these. angzarr's own repository runs them each week, with the
program of its tree, at the commit of this one that its projects are written for.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

import pytest

from .gen import counter_pb2

_REPO = pathlib.Path(__file__).resolve().parents[2]
_PROGRAM = pathlib.Path(
    os.environ.get("ANGZARR_PROGRAM") or _REPO / "build" / "angzarr"
)

pytestmark = pytest.mark.skipif(
    not _PROGRAM.is_file(),
    reason=f"no angzarr program at {_PROGRAM}: name one in ANGZARR_PROGRAM",
)

_STEPS = ("launch", "serving", "describe", "handle", "shutdown")
_INPUTS = {
    "aggregate": ("counter", "--command", "test.counter.IncreaseBy"),
    "policy": ("reserving", "--event", "test.counter.Increased"),
    "projector": ("totals", "--event", "test.counter.Increased"),
    "reactor": ("booking", "--event", "test.counter.Increased"),
}


def _config(kind: str, component: str) -> str:
    launch = [sys.executable, "-m", "tests.router.child_hand", kind]
    return f"""\
schema_version: 7
components:
  {component}:
    launch: {json.dumps(launch)}
    dir: {json.dumps(str(_REPO))}
supervision:
  handshake_timeout_ms: 30000
"""


@pytest.mark.parametrize("kind", sorted(_INPUTS))
def test_the_probe_of_a_component_written_in_python_passes(kind, tmp_path):
    component, option, type_name = _INPUTS[kind]
    (tmp_path / "angzarr.yaml").write_text(_config(kind, component))
    # An IncreaseBy of nothing is refused, and a refusal fails the probe.
    payload = counter_pb2.IncreaseBy(n=2) if kind == "aggregate" else None
    (tmp_path / "payload").write_bytes(payload.SerializeToString() if payload else b"")
    probed = subprocess.run(
        [str(_PROGRAM), "probe", component, "--format", "text"]
        + ["--config", str(tmp_path / "angzarr.yaml")]
        + [option, f"type.googleapis.com/{type_name}"]
        + ["--payload", str(tmp_path / "payload")]
        + ([] if kind == "aggregate" else ["--aggregate", "alpha"]),
        check=False,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=90,
    )
    said = probed.stdout + probed.stderr
    assert probed.returncode == 0, said
    steps = [line.split() for line in probed.stdout.splitlines()]
    assert steps == [[step, "passed"] for step in _STEPS], said
