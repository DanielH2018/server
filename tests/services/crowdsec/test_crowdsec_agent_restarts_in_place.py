"""The CrowdSec agent sidecar restarts its agent inside the container, and stops when told to.

A container in restart backoff is not Ready, and takes Traefik or Authelia out of its Service.
The command is its container's PID 1, where an untrapped SIGTERM is ignored. A test process is
not PID 1, so without the trap the shell here dies of the signal, and its exit status and the
agent left running tell the two apart.
"""

import os
import signal
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from _k8s_render import pod_spec, rendered_role_docs

ENTRYPOINT = "/docker_start.sh"
# Bounds each wait, loose enough for a loaded host.
DEADLINE = 15


def _command(role: str) -> list[str]:
    for _role, _tpl, doc in rendered_role_docs(role):
        if doc["kind"] == "Deployment" and doc["metadata"]["name"] == role:
            [agent] = [
                c for c in pod_spec(doc)["containers"] if c["name"] == "crowdsec-agent"
            ]
            return agent["command"]
    raise AssertionError(f"the {role} Deployment did not render")


def _await(met: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + DEADLINE
    while not met():
        assert time.monotonic() < deadline, f"timed out waiting until {what}"
        time.sleep(0.05)


@contextmanager
def _sidecar(role: str, entrypoint: str, tmp_path: Path) -> Iterator[subprocess.Popen]:
    """The role's rendered command, with `entrypoint` as the image's own script."""
    shell, flag, script = _command(role)
    assert script.count(ENTRYPOINT) == 1
    assert script.count("sleep 30") == 1
    stub = tmp_path / "docker_start.sh"
    stub.write_text(entrypoint)
    script = script.replace(ENTRYPOINT, str(stub)).replace("sleep 30", "sleep 0.1")
    with (tmp_path / "out").open("w") as stream:
        proc = subprocess.Popen(
            [shell, flag, script],
            stdout=stream,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    try:
        yield proc
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


@pytest.mark.parametrize("role", ["traefik", "authelia"])
def test_a_start_that_keeps_failing_is_logged_and_tried_again(role, tmp_path):
    out = tmp_path / "out"
    with _sidecar(role, "exit 3\n", tmp_path) as proc:
        _await(lambda: out.read_text().count("exited 3") >= 3, "three failures logged")
        assert proc.poll() is None


def test_a_stop_request_reaches_the_agent_and_ends_the_container(tmp_path):
    out = tmp_path / "out"
    agent = (
        "trap 'echo stopped; exit 0' TERM\necho up\nwhile true; do sleep 0.05; done\n"
    )
    with _sidecar("traefik", agent, tmp_path) as proc:
        _await(lambda: "up" in out.read_text(), "the agent runs")
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=DEADLINE) == 0
        assert out.read_text().split() == ["up", "stopped"]
