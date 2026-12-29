"""What the longhorn-reconcile role renders, held to what the script needs.

The script's behaviour is in test_longhorn_reconcile.py. These cases read the render: the
ConfigMap's tier lists against the role's keys and the script's own validation, and the
grants against the CSI sidecars, which the `longhorn` role's Setting owns.

Run: uv run pytest k8s/roles/longhorn-reconcile/tests/test_longhorn_reconcile_render.py
"""

import json

import longhorn_reconcile as lr
from _helpers import load_defaults
from _k8s_render import render_role_template
from _role_copy import env_of
from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES
from lib.service_tiers import resolved_tier_lists

ROLE = K8S_ROLES / "longhorn-reconcile"
DEFAULTS = load_defaults(ROLE)


def _docs(template: str) -> list[dict]:
    return [
        as_object(doc, template)
        for doc in yaml_fast.safe_load_all(
            render_role_template("longhorn-reconcile", template)
        )
    ]


def test_the_configmap_tiers_are_the_three_lists_of_the_role_defaults(tmp_path):
    """The ConfigMap renders the role's three keys, and Python readers derive the same lists."""
    (configmap,) = _docs("configmap.yaml")
    path = tmp_path / "tiers.json"
    path.write_text(configmap["data"]["tiers.json"])
    lr.load_tiers(path)  # raises on a claim that is on both backup lists
    tiers = json.loads(path.read_text())
    keys = resolved_tier_lists(DEFAULTS)
    assert tiers["r2"] == keys["k3s_longhorn_r2_volumes"]
    assert tiers["weekly"] == keys["k3s_longhorn_weekly_volumes"]
    assert tiers["nobackup"] == keys["k3s_longhorn_nobackup_volumes"]
    # Non-vacuity: each list has members, so an equality of two empty lists cannot pass.
    assert tiers["r2"] and tiers["weekly"] and tiers["nobackup"]
    assert "homelab/traefik-acme" in tiers["r2"]


def test_the_cronjob_limits_the_snapshots_of_jellyfins_claim_alone():
    """Named member: a claim renamed in jellyfin's defaults would leave the job limiting nothing."""
    # fact: k8s/roles/jellyfin/CLAUDE.md#The snapshot cap is deliberately loose and derived from the PVC size; keep the pre-apply snapshot armed
    (cronjob,) = _docs("cronjob.yaml")
    claim = load_defaults(K8S_ROLES / "jellyfin")["jellyfin_k8s_claim"]
    env = env_of(cronjob["spec"]["jobTemplate"])
    assert env["RECONCILE_SNAPSHOT_LIMIT_CLAIMS"] == f"homelab/{claim}"


def test_the_role_grants_nothing_on_deployments():
    # fact: k8s/roles/longhorn-reconcile/CLAUDE.md#Don't write Deployments from this job, don't delete the role, and never change a group label by a byte
    # fact: k8s/roles/longhorn-reconcile/CLAUDE.md#longhorn-reconcile — the hourly job that holds each volume in its backup tier
    rules = [r for d in _docs("rbac.yaml") if d["kind"] == "Role" for r in d["rules"]]
    assert {r["resources"][0] for r in rules} == {"volumes"}
