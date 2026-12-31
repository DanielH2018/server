"""daniel-pi5's upgrade: its Job's script, and that no part of a deploy waits for its Plan.

The script runs as its Job runs it, through `sh -c` with the rendered Plan's own arguments, over a
fake host tree. `hosts/lib/tests/k3s/test_k3s_gates_checks.py` holds the windowed restart's half.

Run: uv run pytest k8s/roles/k3s-pi/tests/test_k3s_pi_upgrade.py
"""

import hashlib
import os
import re
import subprocess
from pathlib import Path

import pytest
from _role_copy import manifest_docs, render_role, render_role_copy

from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import role_defaults
from lib.proc_testing import fake_bin, run, write_exec
from lib.repo_paths import SYSTEM_UPGRADE_DEFAULTS
from lib.tag_kinds import VERIFY
from renderer.renderer_lib.bundle import flux_files

TAG = "k3s-pi"
SERVERS = "system-upgrade"
OLD, NEW = "v1.37.4+k3s1", "v1.37.5+k3s1"


def _spec() -> dict:
    [plan] = manifest_docs(render_role(TAG).files)
    return plan["spec"]


def _k3s(path: Path, version: str, extra: str = "") -> str:
    """A fake k3s that answers `-v` and `kubectl`; returns its sha256."""
    write_exec(
        path,
        f'[ "$1" = -v ] && echo "k3s version {version} (abc)"\n'
        f'[ "$1" = kubectl ] && cat "$READY"\n{extra}\ntrue',
    )
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Node:
    """A fake host tree, the image's two files, and the environment SUC gives the Job."""

    def __init__(self, root: Path) -> None:
        self.installed = root / "host/usr/local/bin/k3s"
        self.image = root / "opt/k3s"
        self.ready = root / "ready"
        self.called = root / "called"
        self.stubs = root / "stubs"
        (root / "host/var/lib/rancher").mkdir(parents=True)
        self.ready.write_text("True")
        _k3s(self.installed, OLD)
        self.env = {
            **os.environ,
            "HOST": str(root / "host"),
            "NEW_K3S": str(self.image),
            "UPGRADE_SH": str(
                write_exec(
                    root / "upgrade.sh", f'cat /proc/$$/cmdline >"{self.called}"\n'
                )
            ),
            "POLL_S": "0.05",
            "READY": str(self.ready),
            "NODE_NAME": "daniel-pi5",
            "K3S_SHA256": _k3s(self.image, NEW),
            "SYSTEM_UPGRADE_PLAN_LATEST_VERSION": NEW.replace("+", "-"),
        }

    def run(self, step: str, timeout: float = 20) -> subprocess.CompletedProcess:
        container = _spec()[step]
        return run(
            [*container["command"], *container["args"]],
            env=self.env,
            stub_bin=self.stubs,
            timeout=timeout,
        )


@pytest.fixture
def node(tmp_path) -> Node:
    return Node(tmp_path)


@pytest.mark.parametrize(
    ("step", "handed"),
    [("prepare", ["prepare", "k3s-server"]), ("upgrade", ["upgrade"])],
)
def test_each_step_hands_over_to_the_images_script_by_exec(node, step, handed):
    result = node.run(step)
    assert result.returncode == 0, result.stderr
    # The handed-over process is the script alone. A surviving `sh -c` would match upgrade.sh's
    # search for a running k3s.
    assert node.called.read_text().split("\0")[1:-1] == [
        node.env["UPGRADE_SH"],
        *handed,
    ]


@pytest.mark.parametrize("fault", ["not-ready", "disk-full"])
def test_prepare_waits_rather_than_fails(node, fault):
    if fault == "not-ready":
        node.ready.write_text("False")
    else:
        fake_bin(node.stubs, df="printf 'h\\nfs 9 9 1024 9%% /\\n'\n")
    with pytest.raises(subprocess.TimeoutExpired) as waited:
        node.run("prepare", timeout=1)
    assert b"waiting: " in (waited.value.stdout or b"")
    assert not node.called.exists()


def test_an_image_whose_k3s_is_not_the_release_is_refused(node):
    node.env["K3S_SHA256"] = "0" * 64
    result = node.run("upgrade")
    assert result.returncode == 1
    assert "the image's k3s hashes to" in result.stderr
    assert not node.called.exists()


def test_a_node_at_the_pin_whose_binary_differs_is_refused(node):
    _k3s(node.installed, NEW, extra="# altered")
    result = node.run("upgrade")
    assert result.returncode == 1
    assert "the node's k3s says" in result.stderr
    assert not node.called.exists()


def test_a_half_written_binary_is_replaced(node):
    node.installed.write_bytes(b"\x7fELF")
    assert node.run("upgrade").returncode == 0
    assert node.called.exists()


def test_the_plan_selects_the_pi_alone_and_an_empty_node_list_pauses_it(tmp_path):
    def hostnames(spec: dict) -> list[str]:
        [clause] = [
            c
            for c in spec["nodeSelector"]["matchExpressions"]
            if c["key"] == "kubernetes.io/hostname"
        ]
        return clause["values"]

    assert hostnames(_spec()) == ["daniel-pi5"]

    def empty_the_list(role: Path) -> None:
        servers = role.parent / SERVERS / "defaults"
        servers.mkdir(parents=True)
        text = SYSTEM_UPGRADE_DEFAULTS.read_text()
        emptied = re.sub(
            r"^system_upgrade_nodes: .*$", "system_upgrade_nodes: []", text, flags=re.M
        )
        (servers / "main.yml").write_text(emptied)

    [paused] = manifest_docs(render_role_copy(tmp_path, TAG, empty_the_list).files)
    assert hostnames(paused["spec"]) == ["no-node-selected"]


def test_the_job_outlasts_a_pi_that_is_off():
    spec = _spec()
    # 0 is no deadline. SUC does not run a failed Job again, so a deadline would end the wait.
    assert spec["jobActiveDeadlineSecs"] == 0
    assert spec["tolerations"] == [
        {
            "key": "homelab/host",
            "operator": "Equal",
            "value": "daniel-pi5",
            "effect": "NoSchedule",
        },
        {"key": "node.kubernetes.io/not-ready", "operator": "Exists"},
        {"key": "node.kubernetes.io/unreachable", "operator": "Exists"},
    ]


def test_no_kustomization_judges_the_pis_job():
    """Flux reads a Plan as healthy unless an expression judges it, and no other object is the Pi's."""
    [plan] = manifest_docs(render_role(TAG).files)
    assert plan["metadata"]["name"] == "k3s-pi"
    servers = render_role(SERVERS)
    names = {d["metadata"]["name"] for d in manifest_docs(servers.files)}
    assert {"k3s-server", "k3s-agent"} <= names
    assert "k3s-pi" not in names
    assert "daniel-pi5" not in "".join(servers.kinds[VERIFY].values())

    defaults, problems = role_defaults([TAG, SERVERS])
    assert problems == []
    flux = flux_files({TAG: False, SERVERS: False}, "600s", defaults=defaults)

    def judged(tag: str) -> bool:
        docs = yaml_fast.safe_load_all(flux[f"flux/{tag}.yaml"])
        [spec] = [as_object(d, tag)["spec"] for d in docs]
        return "healthCheckExprs" in as_object(spec, tag)

    assert judged(SERVERS)
    assert not judged(TAG)
