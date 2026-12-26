"""Tests for the Claims line of a k8s role's "At a glance" block: each claim and its tier.

The tier comes from
`catalog_backup.claim_tiers` over the longhorn-reconcile role's tier lists, so each test moves a
claim between lists and checks the line moves with it.
"""

import yaml

from docs import gen_role_glance as g
from lib.estate import Inventory


def _declare(role, **classes):
    """Write `role`'s defaults: one `k8s_claims` entry per claim, `media_data` as `media-data`."""
    (role / "defaults").mkdir(parents=True)
    claims = [
        {"name": name.replace("_", "-"), "storage_class": storage_class}
        for name, storage_class in classes.items()
    ]
    (role / "defaults" / "main.yml").write_text(yaml.safe_dump({"k8s_claims": claims}))


def test_the_committed_blocks_name_a_tier_from_each_list():
    """Non-vacuity: a resolver that stopped matching would print `unknown` everywhere and pass."""
    # `render_block` wraps a long Claims line, so read each doc with its whitespace folded.
    sonarr = " ".join((g.K8S_ROLES / "sonarr" / "CLAUDE.md").read_text().split())
    crowdsec = " ".join((g.K8S_ROLES / "crowdsec" / "CLAUDE.md").read_text().split())
    assert "`sonarr-config` (weekly -> B2 (default target))" in sonarr
    assert "`media-data` (not Longhorn (media-local))" in sonarr
    assert (
        "`crowdsec-db` (no backup (listed in k3s_longhorn_nobackup_volumes))"
        in crowdsec
    )


def test_stale_k8s_docs_derives_the_r2_set_from_the_injected_service_list(tmp_path):
    """The role's R2 expression reads the estate the generator was given, not the repo."""
    roles = tmp_path / "roles"
    role = roles / "svc"
    _declare(role, svc_config="longhorn")
    (role / "CLAUDE.md").write_text(f"# svc\n\n{g.HEADING}\n")
    k3s_defaults = tmp_path / "k3s.yml"
    k3s_defaults.write_text(
        yaml.safe_dump(
            {
                "k3s_longhorn_r2_volumes": "{{ services | longhorn_r2_claims("
                "k8s_namespace) }}"
            }
        )
    )
    entry = {
        "name": "svc",
        "tier": "home-edge",
        "backup_claims": ["svc-config"],
    }
    services = tmp_path / "services.yml"
    services.write_text(yaml.safe_dump({"containers_list": [entry]}))
    estate_vars = tmp_path / "estate-vars.yml"
    estate_vars.write_text("k8s_namespace: lab\n")
    estate = g.Estate(
        Inventory(
            estate_vars=estate_vars,
            k8s_vars=tmp_path / "k8s-vars.yml",
            host_vars=tmp_path / "hosts",
            services=services,
        )
    )
    g.stale_k8s_docs(
        write=True, estate=estate, k8s_roles=roles, k3s_defaults=k3s_defaults
    )
    assert "`svc-config` (daily -> R2)" in (role / "CLAUDE.md").read_text()
