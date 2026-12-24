"""`cluster_dry_run.py` dry-runs the stub render, creates each admission policy, and sends no Secret or RBAC.

Run: uv run pytest scripts/validate/tests/renders/test_validate_cluster_dry_run.py
"""

import subprocess
import tempfile
from pathlib import Path

from lib import yaml_fast
from lib.json_types import as_object

from validate import cluster_dry_run


def _run(
    role: str = "cluster-base",
    returncodes: tuple[int, int] = (0, 0),
) -> tuple[int, list[list[str]], list[list[dict]]]:
    """Run `main` over `role`; each kubectl call exits with the next of `returncodes`."""
    calls: list[list[str]] = []
    sent: list[list[dict]] = []

    def fake_run(
        argv: list[str], *, input: str, **_: object
    ) -> subprocess.CompletedProcess[str]:
        code = returncodes[len(calls)]
        calls.append(argv)
        sent.append(
            [
                as_object(doc, "kubectl input")
                for doc in yaml_fast.safe_load_all(input)
                if doc
            ]
        )
        return subprocess.CompletedProcess(argv, code, "", "")

    code = cluster_dry_run.main(
        ["--role", role, "--kubeconfig", "/k/dryrun"], run=fake_run
    )
    return code, calls, sent


def test_the_render_is_applied_and_its_policy_created_as_server_dry_runs() -> None:
    code, calls, sent = _run()
    assert code == 0
    kubeconfig = ["kubectl", "--kubeconfig", str(Path("/k/dryrun"))]
    assert calls == [
        [
            *kubeconfig,
            "apply",
            "--server-side",
            "--dry-run=server",
            "--force-conflicts",
            "--field-manager=homelab-dryrun",
            "-f",
            "-",
        ],
        [*kubeconfig, "create", "--dry-run=server", "-f", "-"],
    ]
    applied, created = sent
    assert {doc["kind"] for doc in applied} >= {
        "ServiceAccount",
        "PriorityClass",
        "ConfigMap",
    }
    assert [doc["kind"] for doc in created] == ["ValidatingAdmissionPolicy"]
    assert created[0]["metadata"]["generateName"] == "homelab-dryrun-"
    assert "name" not in created[0]["metadata"]
    assert created[0]["spec"]["validations"]


def test_no_secret_rbac_or_binding_reaches_kubectl() -> None:
    _, _, sent = _run()
    kinds = {doc["kind"] for docs in sent for doc in docs}
    assert kinds.isdisjoint(
        {
            "Secret",
            "ClusterRole",
            "ClusterRoleBinding",
            "Role",
            "RoleBinding",
            "ValidatingAdmissionPolicyBinding",
        }
    ), kinds


def test_a_vendored_manifest_is_applied_whole_and_its_patch_is_not() -> None:
    """metallb patches its vendored `speaker`; the patch alone is a second, partial DaemonSet."""
    _, _, sent = _run(role="metallb")
    speakers = [
        doc
        for docs in sent
        for doc in docs
        if (doc["kind"], doc["metadata"]["name"]) == ("DaemonSet", "speaker")
    ]
    assert len(speakers) == 1
    assert speakers[0]["spec"]["selector"]


def test_a_kubectl_refusal_is_the_exit_code() -> None:
    assert _run(returncodes=(1, 0))[0] == 1


def test_a_refused_policy_create_is_the_exit_code() -> None:
    assert _run(returncodes=(0, 1))[0] == 1


def test_the_render_is_written_on_disk(monkeypatch) -> None:
    # /tmp is a tmpfs with a per-user quota that other sessions' files can fill. A temporary
    # directory made with no `dir=` fails here.
    monkeypatch.setattr(tempfile, "tempdir", "/nonexistent")
    assert _run()[0] == 0
