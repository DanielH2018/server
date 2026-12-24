"""The CrowdSec agent sidecar restarts its agent inside the container, and stops when told to.

A container in restart backoff is not Ready, and takes Traefik or Authelia out of its Service.
The command is its container's PID 1, where an untrapped SIGTERM is ignored. A test process is
not PID 1, so without the trap the shell here dies of the signal, and its exit status and the
agent left running tell the two apart.
"""

import signal
from pathlib import Path

import pytest
from _container_script import DEADLINE, running, wait_until
from _k8s_render import pod_spec, rendered_role_docs

ENTRYPOINT = "/crowdsec_start.sh"


def _rendered(role: str) -> list[str]:
    for _role, _tpl, doc in rendered_role_docs(role):
        if doc["kind"] == "Deployment" and doc["metadata"]["name"] == role:
            [agent] = [
                c for c in pod_spec(doc)["containers"] if c["name"] == "crowdsec-agent"
            ]
            return agent["command"]
    raise AssertionError(f"the {role} Deployment did not render")


def _command(role: str, entrypoint: str, tmp_path: Path) -> list[str]:
    """The role's rendered command, with `entrypoint` as the image's own script."""
    shell, flag, script = _rendered(role)
    assert script.count(ENTRYPOINT) == 1
    assert script.count("sleep 30") == 1
    stub = tmp_path / "crowdsec_start.sh"
    stub.write_text(entrypoint)
    script = script.replace(ENTRYPOINT, str(stub)).replace("sleep 30", "sleep 0.1")
    return [shell, flag, script]


@pytest.mark.parametrize("role", ["traefik", "authelia"])
def test_a_start_that_keeps_failing_is_logged_and_tried_again(role, tmp_path):
    out = tmp_path / "out"
    with running(_command(role, "exit 3\n", tmp_path), out) as proc:
        wait_until(
            lambda: out.read_text().count("exited 3") >= 3, "three failures logged"
        )
        assert proc.poll() is None


# The delay before each command lands the signal between the agent's start and the next line.
@pytest.mark.parametrize("prelude", ["", "trap 'sleep 0.3' DEBUG\n"])
def test_a_stop_request_reaches_the_agent_and_ends_the_container(prelude, tmp_path):
    out = tmp_path / "out"
    agent = (
        "trap 'echo stopped; exit 0' TERM\necho up\nwhile true; do sleep 0.05; done\n"
    )
    shell, flag, script = _command("traefik", agent, tmp_path)
    with running([shell, flag, prelude + script], out) as proc:
        wait_until(lambda: "up" in out.read_text(), "the agent runs")
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=DEADLINE) == 0
        assert out.read_text().split() == ["up", "stopped"]
