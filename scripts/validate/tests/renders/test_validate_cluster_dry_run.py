"""`cluster_dry_run.py` dry-runs the stub render and never sends a Secret, RBAC or admission object.

Run: uv run pytest scripts/validate/tests/renders/test_validate_cluster_dry_run.py
"""

import subprocess
from pathlib import Path

from lib import yaml_fast

from validate import cluster_dry_run


def _run_cluster_base(returncode: int = 0) -> tuple[int, list[list[str]], list[dict]]:
    calls: list[list[str]] = []
    sent: list[dict] = []

    def fake_run(
        argv: list[str], *, input: str, **_: object
    ) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        sent.extend(doc for doc in yaml_fast.safe_load_all(input) if doc)
        return subprocess.CompletedProcess(argv, returncode, "", "")

    code = cluster_dry_run.main(
        ["--role", "cluster-base", "--kubeconfig", "/k/dryrun"], run=fake_run
    )
    return code, calls, sent


def test_the_render_is_applied_as_a_server_dry_run_with_the_given_kubeconfig() -> None:
    code, calls, sent = _run_cluster_base()
    assert code == 0
    assert calls == [
        [
            "kubectl",
            "--kubeconfig",
            str(Path("/k/dryrun")),
            "apply",
            "--server-side",
            "--dry-run=server",
            "--force-conflicts",
            "--field-manager=homelab-dryrun",
            "-f",
            "-",
        ]
    ]
    assert {doc["kind"] for doc in sent} >= {
        "ServiceAccount",
        "PriorityClass",
        "ConfigMap",
    }


def test_no_secret_rbac_or_admission_object_reaches_kubectl() -> None:
    _, _, sent = _run_cluster_base()
    kinds = {doc["kind"] for doc in sent}
    assert kinds.isdisjoint(
        {
            "Secret",
            "ClusterRole",
            "ClusterRoleBinding",
            "Role",
            "RoleBinding",
            "ValidatingAdmissionPolicy",
            "ValidatingAdmissionPolicyBinding",
        }
    ), kinds


def test_a_kubectl_refusal_is_the_exit_code() -> None:
    code, _, _ = _run_cluster_base(returncode=1)
    assert code == 1
