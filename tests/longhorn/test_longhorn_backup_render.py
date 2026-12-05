"""The `longhorn-backup` render: the arm flags, the Secrets and the Kustomization (H1.7b).

The plan's *Verification* section asks for these as permanent tests. Each case renders the
role's templates with `_k8s_render.render_role_template`, which lays `overrides` over the role's
defaults, so a flag flips while the template stays fixed.

- Each arm flag blanks its own target's `backupTargetURL` and no other's, and an armed render
  carries a URL on each. The incident lever (ADR-0007) rests on this: blanking B2 must not blank
  R2.
- The two credential Secrets render `stringData` with the three S3 keys, and `AWS_ENDPOINTS`
  follows the region variable. The `data:`/`b64encode` form of H1.7a's predecessor is gone.
- The etcd snapshot Secret k3s reads (H2.8a) renders into `kube-system` with the R2 target's
  region, and the census names it.
- The Kustomization Flux applies carries no `suspend` field: H1 never suspends this tag (D5.1b's
  `flux_suspend` is the only temporary stop).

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
DEFAULT_TARGET = "longhorn-backuptarget-default.yaml.j2"
R2_TARGET = "longhorn-backuptarget-r2.yaml.j2"
B2_SECRET = "longhorn-b2-secret.yaml.j2"
R2_SECRET = "longhorn-r2-secret.yaml.j2"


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


def test_an_armed_render_names_the_bucket_region_and_prefix():
    assert _url(DEFAULT_TARGET, k3s_longhorn_b2_region="us-west-004").endswith(
        "@us-west-004/longhorn"
    )
    assert _url(R2_TARGET).endswith("@auto/longhorn")


def test_the_b2_target_renders_the_inventory_bucket_as_a_literal():
    """Inventory's `k3s_longhorn_b2_bucket` is the one copy, and the probe reads it too."""
    bucket = shared_vars()["k3s_longhorn_b2_bucket"]
    assert bucket
    assert _url(DEFAULT_TARGET, k3s_longhorn_b2_region="us-west-004") == (
        f"s3://{bucket}@us-west-004/longhorn"
    )


def test_the_credential_secrets_render_string_data_with_the_three_s3_keys():
    for template in (B2_SECRET, R2_SECRET):
        doc: dict = as_object(
            yaml_fast.safe_load(render_role_template(ROLE, template, {})), template
        )
        assert doc["kind"] == "Secret"
        assert "data" not in doc
        assert set(doc["stringData"]) == {
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "AWS_ENDPOINTS",
        }


def test_the_b2_endpoint_follows_the_region_variable():
    doc: dict = as_object(
        yaml_fast.safe_load(
            render_role_template(
                ROLE, B2_SECRET, {"k3s_longhorn_b2_region": "us-west-004"}
            )
        ),
        B2_SECRET,
    )
    assert (
        doc["stringData"]["AWS_ENDPOINTS"] == "https://s3.us-west-004.backblazeb2.com"
    )


def test_the_kustomization_flux_applies_carries_no_suspend(tmp_path):
    out = tmp_path / "out"
    assert homelab_render.main(["cluster", "--out", str(out), "--role", ROLE]) == 0
    kustomization: dict = as_object(
        yaml_fast.safe_load((out / "flux" / f"{ROLE}.yaml").read_text()),
        f"{ROLE}.yaml",
    )
    assert kustomization["kind"] == "Kustomization"
    assert "suspend" not in kustomization["spec"]


ETCD_SECRET = "k3s-etcd-snapshot-s3-secret.yaml.j2"


def test_the_etcd_s3_secret_region_follows_the_r2_targets_region():
    """k3s uploads etcd snapshots to the same R2 account the `r2` BackupTarget uses (H2.8a)."""
    region = "eu-test-1"
    doc: dict = as_object(
        yaml_fast.safe_load(
            render_role_template(ROLE, ETCD_SECRET, {"k3s_longhorn_r2_region": region})
        ),
        ETCD_SECRET,
    )
    target_region = (
        _url(R2_TARGET, k3s_longhorn_r2_region=region).split("@")[1].split("/")[0]
    )
    assert doc["stringData"]["etcd-s3-region"] == target_region == region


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
    cluster_base: dict = as_object(
        yaml_fast.safe_load((out / "flux" / "cluster-base.yaml").read_text()),
        "cluster-base.yaml",
    )
    assert "postBuild" not in cluster_base["spec"]
    # The census names the Secret, so a render that drops it fails the bundle check.
    assert bundle_census.member_census(out, [ROLE]) == []
