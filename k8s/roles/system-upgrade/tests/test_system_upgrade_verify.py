"""system-upgrade's verify Jobs: the script fails a node whose k3s binary differs from the pin.

The script tests run the Job's entry point with a stand-in for the Node read and a
fixture binary. The render tests render the tree through `render_tag`, so the Jobs are checked
as Flux receives them in `system-upgrade-verify`. ADR-0025 records the decision.

Run: uv run pytest k8s/roles/system-upgrade/tests/test_system_upgrade_verify.py
"""

import functools
import hashlib

import pytest

import flux_job_verify
import system_upgrade_verify
from _role_copy import env_of, manifest_docs, render_role
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import K8S_ROLES
from lib.tag_kinds import VERIFY

TAG = "system-upgrade"
DEFAULTS: dict = as_object(
    yaml_fast.safe_load((K8S_ROLES / TAG / "defaults/main.yml").read_text()),
    "defaults/main.yml",
)
BINARY = b"fixture k3s binary"
SUM = hashlib.sha256(BINARY).hexdigest()
VERSION = "v1.37.2+k3s1"


@pytest.fixture
def env(tmp_path) -> dict[str, str]:
    binary = tmp_path / "k3s"
    binary.write_bytes(BINARY)
    return {
        "NODE_NAME": "daniel-server",
        "K3S_VERSION": VERSION,
        "K3S_SHA256": SUM,
        "K3S_BINARY": str(binary),
    }


def _reader(kubelet: str | None):
    def read(name: str) -> dict:
        assert name == "daniel-server"
        info = {} if kubelet is None else {"kubeletVersion": kubelet}
        return {"status": {"nodeInfo": info}}

    return read


def _main(env: dict[str, str], read) -> int:
    """Run the Job's entry point as its `__main__` block does, reading the node through `read`."""
    run = functools.partial(system_upgrade_verify.run, read=read)
    return flux_job_verify.main(
        "system-upgrade-verify", system_upgrade_verify.__doc__, run, [], env
    )


def test_a_binary_matching_the_pin_passes(env, capsys):
    assert _main(env, _reader(VERSION)) == 0
    assert f"matches {SUM}" in capsys.readouterr().out


def test_a_binary_at_the_pin_with_another_sum_fails_and_names_the_node(env, capsys):
    env["K3S_SHA256"] = "0" * 64
    assert _main(env, _reader(VERSION)) == 1
    err = capsys.readouterr().err
    assert f"node daniel-server: the k3s binary hashes to {SUM}" in err
    assert "0" * 64 in err


def test_a_node_on_another_version_reads_pending(env, capsys):
    """A hold can leave a node on the old version while the pin moved."""
    env["K3S_SHA256"] = "0" * 64
    assert _main(env, _reader("v1.36.4+k3s1")) == 0
    out = capsys.readouterr().out
    assert "pending, its binary is unchecked" in out
    assert "delete this Job" in out


@pytest.mark.parametrize("kubelet", [None, ""], ids=["absent", "empty"])
def test_a_node_reporting_no_version_fails(env, kubelet):
    assert _main(env, _reader(kubelet)) == 1


def test_an_unreadable_binary_fails(env, tmp_path, capsys):
    env["K3S_BINARY"] = str(tmp_path / "missing")
    assert _main(env, _reader(VERSION)) == 1
    assert "cannot read the k3s binary" in capsys.readouterr().err


@pytest.fixture(scope="module")
def jobs() -> list[dict]:
    docs = manifest_docs(render_role(TAG).kinds[VERIFY])
    return [doc for doc in docs if doc["kind"] == "Job"]


def test_each_selected_node_gets_one_job_pinned_to_it(jobs):
    nodes = DEFAULTS["system_upgrade_nodes"]
    assert {"daniel-box", "daniel-server"} <= set(nodes)
    assert sorted(
        job["spec"]["template"]["spec"]["nodeSelector"]["kubernetes.io/hostname"]
        for job in jobs
    ) == sorted(nodes)
    for job in jobs:
        env = env_of(job)
        pod = job["spec"]["template"]["spec"]
        assert env["NODE_NAME"] == pod["nodeSelector"]["kubernetes.io/hostname"]
        assert (env["K3S_VERSION"], env["K3S_SHA256"]) == (
            DEFAULTS["k3s_version"],
            DEFAULTS["k3s_binary_sha256_amd64"],
        )
        assert pod["serviceAccountName"] == "k3s-plan"


def test_the_job_mounts_only_the_k3s_binary_from_the_host_read_only(jobs):
    assert jobs
    for job in jobs:
        pod = job["spec"]["template"]["spec"]
        host = [v for v in pod["volumes"] if "hostPath" in v]
        assert [v["hostPath"] for v in host] == [
            {"path": "/usr/local/bin/k3s", "type": "File"}
        ]
        (container,) = pod["containers"]
        (mount,) = [
            m for m in container["volumeMounts"] if m["name"] == host[0]["name"]
        ]
        assert mount["readOnly"] is True
        assert mount["mountPath"] == env_of(job)["K3S_BINARY"]
