"""n8n's workflow-export CronJob: where it runs, what it mounts, and what its script leaves.

The script test runs the rendered shell against a scratch directory, with a stand-in `n8n` on
PATH that writes the workflow files it is told to, or fails.

Run: uv run pytest k8s/roles/n8n/tests/test_n8n_export.py
"""

import os
from pathlib import Path

import pytest
from _k8s_render import rendered_docs

from lib.proc_testing import fake_bin, run

FAKE_N8N = """#!/bin/sh
[ -z "$FAIL" ] || exit 1
for arg in "$@"; do
  case "$arg" in --output=*) out="${arg#--output=}" ;; esac
done
for id in $WORKFLOWS; do
  echo '{}' > "$out/$id.json"
done
"""


@pytest.fixture(scope="module")
def pod() -> dict:
    (cronjob,) = [
        doc
        for role, _template, doc in rendered_docs()
        if role == "n8n" and doc.get("kind") == "CronJob"
    ]
    assert cronjob["metadata"]["name"] == "n8n-export"
    return cronjob["spec"]["jobTemplate"]["spec"]["template"]


def _script(pod: dict) -> str:
    (container,) = pod["spec"]["containers"]
    return container["command"][2]


def test_the_export_runs_beside_n8n_and_is_not_selected_as_n8n(pod):
    # fact: k8s/roles/n8n/CLAUDE.md#The nightly workflow export (the autonomous-role contract)
    (term,) = pod["spec"]["affinity"]["podAffinity"][
        "requiredDuringSchedulingIgnoredDuringExecution"
    ]
    assert term["labelSelector"] == {"matchLabels": {"app": "n8n"}}
    assert term["topologyKey"] == "kubernetes.io/hostname"
    assert pod["metadata"]["labels"]["app"] != "n8n"


def test_the_export_reads_n8n_data_and_writes_the_export_claim(pod):
    claims = {
        volume["name"]: volume["persistentVolumeClaim"]["claimName"]
        for volume in pod["spec"]["volumes"]
        if "persistentVolumeClaim" in volume
    }
    (container,) = pod["spec"]["containers"]
    mounts = {
        mount["mountPath"]: claims.get(mount["name"])
        for mount in container["volumeMounts"]
    }
    assert mounts["/home/node/.n8n"] == "n8n-data"
    assert mounts["/export"] == "n8n-export"


def test_the_export_takes_every_workflow_and_no_credentials(pod):
    # fact: k8s/roles/n8n/CLAUDE.md#The nightly workflow export (the autonomous-role contract)
    script = _script(pod)
    assert "n8n export:workflow --all --pretty --separate" in script
    assert "export:credentials" not in script
    assert "--decrypted" not in script


def _run(script: str, tmp_path: Path, workflows: str, fail: bool = False) -> int:
    stubs = fake_bin(tmp_path / "bin", n8n=FAKE_N8N)
    local = script.replace("/export", str(tmp_path / "export"))
    (tmp_path / "export").mkdir(exist_ok=True)
    env = {**os.environ, "WORKFLOWS": workflows, "FAIL": "1" if fail else ""}
    return run(["/bin/sh", "-euc", local], env=env, stub_bin=stubs).returncode


def _exported(tmp_path: Path) -> set[str]:
    return {path.name for path in (tmp_path / "export" / "workflows").iterdir()}


def test_a_deleted_workflow_leaves_the_next_export(pod, tmp_path):
    # fact: k8s/roles/n8n/CLAUDE.md#The nightly workflow export (the autonomous-role contract)
    assert _run(_script(pod), tmp_path, "a b") == 0
    assert _run(_script(pod), tmp_path, "a") == 0
    assert _exported(tmp_path) == {"a.json"}


def test_a_failed_export_keeps_the_previous_one(pod, tmp_path):
    # fact: k8s/roles/n8n/CLAUDE.md#The nightly workflow export (the autonomous-role contract)
    assert _run(_script(pod), tmp_path, "a b") == 0
    assert _run(_script(pod), tmp_path, "", fail=True) != 0
    assert _exported(tmp_path) == {"a.json", "b.json"}
