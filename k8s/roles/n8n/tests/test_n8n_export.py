"""n8n's workflow-export CronJob: where it runs, what it mounts, and what its script leaves.

The script tests run the rendered shell against a scratch directory that stands in for the live
`n8n-data` claim, with a stand-in `n8n` on PATH. It writes the workflow files it is told to, or
fails, and writes to the database it was pointed at, as the real CLI's startup can.

Run: uv run pytest k8s/roles/n8n/tests/test_n8n_export.py
"""

import os
from pathlib import Path

import pytest
from _k8s_render import rendered_docs

from lib.proc_testing import fake_bin, run

FAKE_N8N = """#!/bin/sh
[ -z "$FAIL" ] || exit 1
echo migrated >> "$N8N_USER_FOLDER/.n8n/database.sqlite"
for arg in "$@"; do
  case "$arg" in --output=*) out="${arg#--output=}" ;; esac
done
for id in $WORKFLOWS; do
  echo '{}' > "$out/$id.json"
done
"""

# A `cp` that copies, then changes the copy, as a database mid-write reads twice.
MOVING_CP = """#!/bin/sh
/bin/cp "$@"
for last in "$@"; do :; done
echo "$$" >> "$last/database.sqlite"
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


def test_the_export_reads_n8n_data_read_only_and_writes_the_export_claim(pod):
    # fact: k8s/roles/n8n/CLAUDE.md#The nightly workflow export (the autonomous-role contract)
    volumes = {
        volume["name"]: volume["persistentVolumeClaim"]
        for volume in pod["spec"]["volumes"]
        if "persistentVolumeClaim" in volume
    }
    (container,) = pod["spec"]["containers"]
    mounts = {mount["mountPath"]: mount for mount in container["volumeMounts"]}
    data = mounts["/n8n-data"]
    assert volumes[data["name"]] == {"claimName": "n8n-data", "readOnly": True}
    assert data["readOnly"] is True
    assert volumes[mounts["/export"]["name"]]["claimName"] == "n8n-export"
    env = {e["name"]: e["value"] for e in container["env"]}
    assert not env["N8N_USER_FOLDER"].startswith("/n8n-data")


def test_the_export_takes_every_workflow_and_no_credentials(pod):
    # fact: k8s/roles/n8n/CLAUDE.md#The nightly workflow export (the autonomous-role contract)
    script = _script(pod)
    assert "n8n export:workflow --all --pretty --separate" in script
    assert "export:credentials" not in script
    assert "--decrypted" not in script


def _run(
    pod: dict, tmp_path: Path, workflows: str, fail: bool = False, **stubs: str
) -> int:
    live = tmp_path / "n8n-data"
    live.mkdir(exist_ok=True)
    (live / "database.sqlite").write_text("rows\n")
    (tmp_path / "export").mkdir(exist_ok=True)
    bin_dir = fake_bin(tmp_path / "bin", n8n=FAKE_N8N, sleep="#!/bin/sh\n", **stubs)
    script = _script(pod)
    for path in ("/tmp", "/n8n-data", "/export"):
        script = script.replace(path, str(tmp_path / path.lstrip("/")))
    (container,) = pod["spec"]["containers"]
    (folder,) = [e["value"] for e in container["env"] if e["name"] == "N8N_USER_FOLDER"]
    env = {
        **os.environ,
        "N8N_USER_FOLDER": folder.replace("/tmp", str(tmp_path / "tmp")),
        "WORKFLOWS": workflows,
        "FAIL": "1" if fail else "",
    }
    return run(["/bin/sh", "-euc", script], env=env, stub_bin=bin_dir).returncode


def _exported(tmp_path: Path) -> set[str]:
    return {path.name for path in (tmp_path / "export" / "workflows").iterdir()}


def test_a_deleted_workflow_leaves_the_next_export(pod, tmp_path):
    # fact: k8s/roles/n8n/CLAUDE.md#The nightly workflow export (the autonomous-role contract)
    assert _run(pod, tmp_path, "a b") == 0
    assert _run(pod, tmp_path, "a") == 0
    assert _exported(tmp_path) == {"a.json"}


def test_a_failed_export_keeps_the_previous_one(pod, tmp_path):
    # fact: k8s/roles/n8n/CLAUDE.md#The nightly workflow export (the autonomous-role contract)
    assert _run(pod, tmp_path, "a b") == 0
    assert _run(pod, tmp_path, "", fail=True) != 0
    assert _exported(tmp_path) == {"a.json", "b.json"}


def test_the_cli_writes_a_copy_and_never_the_live_database(pod, tmp_path):
    # fact: k8s/roles/n8n/CLAUDE.md#The nightly workflow export (the autonomous-role contract)
    assert _run(pod, tmp_path, "a") == 0
    assert (tmp_path / "n8n-data" / "database.sqlite").read_text() == "rows\n"


def test_a_database_that_never_holds_still_fails_the_run(pod, tmp_path):
    # fact: k8s/roles/n8n/CLAUDE.md#The nightly workflow export (the autonomous-role contract)
    assert _run(pod, tmp_path, "a b") == 0
    assert _run(pod, tmp_path, "a", cp=MOVING_CP) != 0
    assert _exported(tmp_path) == {"a.json", "b.json"}
