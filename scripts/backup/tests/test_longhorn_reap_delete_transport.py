#!/usr/bin/env python3
"""The reaper's own delete transport: the server wait and the client cap above it.

The delete goes through host_lib.kubectl_runner, like the reads, but with a longer timeout
bound to the runner: kubectl's own `--timeout` is a SERVER-side wait, so a client-side cap
under it would kill the process before the server-side bound could ever return. Imported directly
here (not run as a subprocess like test_longhorn_reap_entrypoints.py) so `subprocess.run`
itself can be monkeypatched and its kwargs inspected -- a black-box stub kubectl on PATH only
ever sees argv, never the Python-side `timeout=` the caller passed in. The patch target is
`host_lib.subprocess`, the module the runner's closure actually reads.

Run: uv run pytest scripts/backup/tests/test_longhorn_reap_delete_transport.py
"""

import subprocess

import host_lib
from backup import longhorn_reap
from backup.longhorn_reap_lib import logic


def test_a_delete_passes_both_the_server_wait_and_the_subprocess_cap(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(host_lib.subprocess, "run", fake_run)
    config = logic.parse_reap_config({"LONGHORN_REAP_DELETE_TIMEOUT_S": "100"})
    rc, _out = longhorn_reap._delete_backup("some-cr", config)
    assert rc == 0
    argv, kwargs = calls[0]
    assert "--timeout=100s" in argv
    assert kwargs["timeout"] == 100 + logic.DELETE_TIMEOUT_MARGIN_S, (
        "an unbounded delete hangs the whole run with nothing reported -- one "
        "wedged for 23 minutes that way on 2026-08-16"
    )
