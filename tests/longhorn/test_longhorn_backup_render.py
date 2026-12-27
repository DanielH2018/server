"""The `longhorn-backup` render: the arm flags, the Secrets and the RecurringJobs (H1.7b).

Each case renders one file of the role's builder with `_k8s_render.render_role_template`, which
lays `overrides` over the role's defaults, so a flag flips while the builder stays fixed. The
incident lever (ADR-0007) rests on the arm flags: blanking B2 must not blank R2.

Run: uv run pytest tests/longhorn/test_longhorn_backup_render.py
"""

from deploy_tools import bundle_census
import pytest
from _k8s_render import render_role_template

from lib.estate import shared_vars
from lib import yaml_fast
from lib.json_types import as_object
from renderer import homelab_render

ROLE = "longhorn-backup"
DEFAULT_TARGET = "longhorn-backuptarget-default.yaml"
R2_TARGET = "longhorn-backuptarget-r2.yaml"
B2_SECRET = "longhorn-b2-secret.yaml"
R2_SECRET = "longhorn-r2-secret.yaml"


def _url(template: str, **overrides) -> str:
    doc: dict = as_object(
        yaml_fast.safe_load(render_role_template(ROLE, template, overrides)), template
    )
    return doc["spec"]["backupTargetURL"]


@pytest.mark.parametrize(
    ("b2_armed", "r2_armed"),
    [(True, True), (False, True), (True, False), (False, False)],
)
def test_each_arm_flag_blanks_only_its_own_target(b2_armed, r2_armed):
    flags = {
        "k3s_longhorn_backup_armed": b2_armed,
        "k3s_longhorn_r2_armed": r2_armed,
    }
    assert bool(_url(DEFAULT_TARGET, **flags)) is b2_armed
    assert bool(_url(R2_TARGET, **flags)) is r2_armed


def test_an_armed_target_names_its_bucket_region_and_prefix():
    """Inventory's `k3s_longhorn_b2_bucket` is the one copy, and the probe reads it too."""
    bucket = shared_vars()["k3s_longhorn_b2_bucket"]
    assert bucket
    assert _url(DEFAULT_TARGET, k3s_longhorn_b2_region="us-west-004") == (
        f"s3://{bucket}@us-west-004/longhorn"
    )
    assert _url(R2_TARGET).endswith("@auto/longhorn")


def test_the_credential_secrets_render_string_data_with_the_three_s3_keys():
    region = {"k3s_longhorn_b2_region": "us-west-004"}
    for template, endpoint in (
        (B2_SECRET, "https://s3.us-west-004.backblazeb2.com"),
        (R2_SECRET, ".r2.cloudflarestorage.com"),
    ):
        doc: dict = as_object(
            yaml_fast.safe_load(render_role_template(ROLE, template, region)), template
        )
        assert doc["kind"] == "Secret"
        assert "data" not in doc
        assert set(doc["stringData"]) == {
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "AWS_ENDPOINTS",
        }
        assert doc["stringData"]["AWS_ENDPOINTS"].endswith(endpoint)


def test_no_other_recurring_job_claims_the_default_group():
    """A second job on `default` would back every unlisted volume up twice."""
    docs: list[dict] = [
        as_object(d, "longhorn-recurringjob.yaml")
        for d in yaml_fast.safe_load_all(
            render_role_template(ROLE, "longhorn-recurringjob.yaml")
        )
    ]
    groups = {d["metadata"]["name"]: d["spec"]["groups"] for d in docs}
    assert {f"weekly-backup-d{shard}" for shard in range(7)} <= set(groups)
    assert [name for name in groups if "default" in groups[name]] == ["daily-backup"]


def test_the_etcd_s3_secret_lands_in_kube_system_with_flux_substitution_only_there(
    tmp_path,
):
    """k3s reads `etcd-s3-config-secret` from kube-system only (H2.8a).

    The renderer's kustomization sets no `namespace:`, which would move it. `cluster-base` keeps
    no `postBuild`, so the control plane's own tag never depends on the secrets plane.
    """
    # fact: k8s/roles/longhorn-backup/CLAUDE.md#Forward-only and never pruned; secrets substituted from cluster vars; etcd Secret stays in kube-system
    out = tmp_path / "out"
    assert (
        homelab_render.main(
            ["cluster", "--out", str(out), "--role", ROLE, "--role", "cluster-base"]
        )
        == 0
    )
    directory = out / "cluster" / ROLE
    assert "namespace" not in as_object(
        yaml_fast.safe_load((directory / "kustomization.yaml").read_text()),
        "kustomization.yaml",
    )
    doc: dict = as_object(
        yaml_fast.safe_load(
            (directory / "k3s-etcd-snapshot-s3-secret.yaml").read_text()
        ),
        "k3s-etcd-snapshot-s3-secret.yaml",
    )
    assert doc["metadata"]["namespace"] == "kube-system"
    assert doc["type"] == "etcd.k3s.cattle.io/s3-config-secret"
    assert doc["stringData"]["etcd-s3-bucket"] == "${r2_bucket}"
    # k3s uploads its snapshots to the account the `r2` BackupTarget uses (H2.8a).
    assert f"@{doc['stringData']['etcd-s3-region']}/" in _url(R2_TARGET)
    cluster_base: dict = as_object(
        yaml_fast.safe_load((out / "flux" / "cluster-base.yaml").read_text()),
        "cluster-base.yaml",
    )
    assert "postBuild" not in cluster_base["spec"]
    # The census names the Secret, so a render that drops it fails the bundle check.
    assert bundle_census.member_census(out, [ROLE]) == []
