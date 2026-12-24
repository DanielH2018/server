"""The exportarr sidecar runs exportarr again inside its container, and stops when told to.

A container in restart backoff is not Ready, and takes its *arr app out of the Service. These
run the rendered command under busybox's shell, the one the container's alpine image has, with a
script in place of exportarr's binary.
"""

import shutil
import signal
from pathlib import Path

import pytest
from _container_script import DEADLINE, running, wait_until
from _k8s_render import pod_spec, rendered_role_docs

from lib.estate import shared_vars
from lib.proc_testing import write_exec

ARRS = ("sonarr", "radarr", "lidarr", "prowlarr")


def _command(role: str, exportarr: str, tmp_path: Path) -> list[str]:
    """The role's rendered command and args, with `exportarr` as the mounted image's binary."""
    [pod] = [
        pod_spec(doc)
        for _, _, doc in rendered_role_docs(role)
        if doc["kind"] == "Deployment" and doc["metadata"]["name"] == role
    ]
    [sidecar] = [c for c in pod["containers"] if c["name"] == "exportarr"]
    [volume] = [v for v in pod["volumes"] if "image" in v]
    assert volume["image"]["reference"] == shared_vars()["k8s_exportarr_image"]
    [mount] = [m for m in sidecar["volumeMounts"] if m["name"] == volume["name"]]
    # The upstream Dockerfile puts the binary at the image's root.
    binary = f"{mount['mountPath']}/exportarr"

    shell, flag, script, name = sidecar["command"]
    assert shell == "/bin/sh"
    assert script.count(binary) == 1
    assert script.count("sleep 30") == 1
    stub = tmp_path / "exportarr"
    write_exec(stub, f"#!/bin/sh\n{exportarr}")
    script = script.replace(binary, str(stub)).replace("sleep 30", "sleep 0.1")
    busybox = shutil.which("busybox")
    assert busybox is not None, "these tests need busybox, for its shell"
    return [busybox, "sh", flag, script, name, *sidecar["args"]]


@pytest.mark.parametrize("role", ARRS)
def test_a_start_that_keeps_failing_is_logged_and_tried_again(role, tmp_path):
    out = tmp_path / "out"
    command = _command(role, 'echo "ran for $1"\nexit 1\n', tmp_path)
    with running(command, out) as proc:
        wait_until(
            lambda: out.read_text().count("exportarr exited 1") >= 3,
            "three failures logged",
        )
        assert proc.poll() is None
        assert f"ran for {role}\n" in out.read_text()


def test_a_stop_request_reaches_exportarr_and_ends_the_container(tmp_path):
    out = tmp_path / "out"
    exportarr = (
        "trap 'echo stopped; exit 0' TERM\necho up\nwhile true; do sleep 0.05; done\n"
    )
    with running(_command("sonarr", exportarr, tmp_path), out) as proc:
        wait_until(lambda: "up" in out.read_text(), "exportarr runs")
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=DEADLINE) == 0
        assert out.read_text().split() == ["up", "stopped"]
