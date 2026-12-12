#!/usr/bin/env python3
"""Tests for the Longhorn backup-tier half of scripts/docs/catalog_lib/catalog_backup.py.

Fixture-driven like test_service_catalog.py (the synthetic repo is `_catalog_fixtures`),
with one deliberate exception at the end that reads the real roles. Split out of
test_service_catalog.py when the StorageClass axis took it past the module-length cap.
Run: uv run pytest scripts/docs/tests/test_catalog_backup.py
"""

import shutil

from docs import service_catalog
from _catalog_fixtures import catalog_args, make_repo, write
from docs.catalog_lib.catalog_backup import (
    LonghornTiers,
    backup_tier,
    claim_index,
    claim_tiers,
)
from docs.catalog_lib.catalog_model import K8S_ROLES


def _claim(name, storage_class=None):
    entry = f'  - name: "{name}"\n'
    if storage_class is not None:
        entry += f"    storage_class: {storage_class}\n"
    return entry


def _declare(paths, role, *claims, defaults=""):
    """Declare `claims` as `role`'s `k8s_claims` entries, below the `defaults` lines."""
    write(
        paths["k8s_roles"] / role / "defaults" / "main.yml",
        defaults + "k8s_claims:\n" + "".join(claims),
    )


_MOUNTING_BUILDER = """
def manifests(ctx):
    volumes = [
        {"name": str(i), "persistentVolumeClaim": {"claimName": name}}
        for i, name in enumerate(NAMES)
    ]
    pod = {"containers": [], "volumes": volumes}
    return {
        "deployment.yaml": [
            {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": "app"},
                "spec": {"template": {"spec": pod}},
            }
        ]
    }
"""


def _mount(paths, role, *names):
    """Give `role` a builder whose Deployment mounts `names`, in order."""
    write(
        paths["k8s_roles"] / role / "builder.py",
        f"NAMES = {list(names)!r}\n" + _MOUNTING_BUILDER,
    )


def _row_tier(paths, name):
    return next(
        r for r in service_catalog.build_rows(**catalog_args(paths)) if r.name == name
    ).backup_tier


def _jellyfin_tier(paths, *claims):
    _declare(paths, "jellyfin", *claims)
    return _row_tier(paths, "jellyfin")


def test_backup_tier_literal_pvc_name_in_r2_list(tmp_path):
    paths = make_repo(tmp_path)
    _declare(paths, "authelia", _claim("authelia-config"))
    assert _row_tier(paths, "authelia") == "daily -> R2"


def test_backup_tier_longhorn_class_in_no_list_is_the_default_group(tmp_path):
    paths = make_repo(tmp_path)
    assert _jellyfin_tier(paths, _claim("some-other-claim", "longhorn")) == (
        "daily -> B2 (default group)"
    )


def test_backup_tier_no_pvc_is_stateless_not_unknown(tmp_path):
    paths = make_repo(tmp_path)
    tier = _row_tier(paths, "authelia")
    assert tier == "no PVC (stateless)"
    entry = {"name": "authelia"}
    assert backup_tier(entry, "homelab", LonghornTiers(), paths["k8s_roles"]) == tier


def test_backup_tier_unresolvable_var_is_unknown(tmp_path):
    # No default gives jellyfin_k8s_claim a literal value.
    paths = make_repo(tmp_path)
    tier = _jellyfin_tier(paths, _claim("{{ jellyfin_k8s_claim }}"))
    assert tier.startswith("unknown")


def test_backup_tier_var_resolved_from_role_defaults(tmp_path):
    paths = make_repo(tmp_path)
    _declare(
        paths,
        "jellyfin",
        _claim("{{ jellyfin_k8s_claim }}"),
        defaults="jellyfin_k8s_claim: jellyfin-config\n",
    )
    assert _row_tier(paths, "jellyfin") == "weekly -> B2 (default target)"


def test_backup_tier_finds_pvc_referenced_only_by_claimname(tmp_path):
    paths = make_repo(tmp_path)
    _mount(paths, "jellyfin", "jellyfin-config")
    assert _row_tier(paths, "jellyfin") == "weekly -> B2 (default target)"


def test_multiple_pvcs_report_each_tier_deduplicated(tmp_path):
    paths = make_repo(tmp_path)
    tier = _jellyfin_tier(
        paths,
        _claim("jellyfin-config"),
        _claim("authelia-config"),
        _claim("jellyfin-config"),
    )
    assert tier == "weekly -> B2 (default target); daily -> R2"


def test_backup_tier_class_outside_longhorn_is_not_longhorn(tmp_path):
    # media-volume's shape: a local-path class Longhorn never sees, listed nowhere.
    paths = make_repo(tmp_path)
    assert _jellyfin_tier(paths, _claim("media-data", "media-local")) == (
        "not Longhorn (media-local)"
    )


def test_backup_tier_longhorn_class_is_not_reported_as_not_longhorn(tmp_path):
    paths = make_repo(tmp_path)
    tier = _jellyfin_tier(paths, _claim("some-other-claim", "longhorn"))
    assert not tier.startswith("not Longhorn")


def test_backup_tier_nobackup_class_is_no_backup(tmp_path):
    # karakeep-meili's shape: excluded by class alone, in no list.
    paths = make_repo(tmp_path)
    assert _jellyfin_tier(paths, _claim("karakeep-meili", "longhorn-nobackup")) == (
        "no backup (StorageClass longhorn-nobackup)"
    )


def test_backup_tier_backup_class_off_every_list_is_not_no_backup(tmp_path):
    paths = make_repo(tmp_path)
    tier = _jellyfin_tier(paths, _claim("some-other-claim", "longhorn"))
    assert not tier.startswith("no backup")


def test_backup_tier_reads_a_group_vars_override_of_a_tier_list(tmp_path):
    # An estate-vars override reaches the render, so it must reach the catalogue too.
    paths = make_repo(tmp_path)
    pvc = _claim("jellyfin-config", "longhorn")
    assert _jellyfin_tier(paths, pvc).startswith("weekly")
    write(
        paths["estate_vars"],
        """\
        k8s_namespace: homelab
        k3s_longhorn_weekly_volumes: []
        k3s_longhorn_r2_volumes:
          - homelab/jellyfin-config
        """,
    )
    assert _jellyfin_tier(paths, pvc) == "daily -> R2"


def test_backup_tier_derives_the_r2_set_from_the_injected_service_list(tmp_path):
    paths = make_repo(tmp_path)
    write(paths["estate_vars"], "k8s_namespace: lab\n")
    write(
        paths["k3s_defaults"],
        """\
        k3s_longhorn_r2_volumes: "{{ services | longhorn_r2_claims(k8s_namespace) }}"
        k3s_longhorn_weekly_volumes: []
        k3s_longhorn_nobackup_volumes: []
        """,
    )
    write(
        paths["services"],
        """\
        containers_list:
          - name: svc
            tier: home-edge
            backup_claims: [svc-config]
        """,
    )
    _declare(paths, "svc", _claim("svc-config", "longhorn"))
    assert _row_tier(paths, "svc") == "daily -> R2"


def test_backup_tier_nobackup_list_overrides_a_backup_class(tmp_path):
    paths = make_repo(tmp_path)
    assert _jellyfin_tier(paths, _claim("uptime-kuma-data", "longhorn")) == (
        "no backup (listed in k3s_longhorn_nobackup_volumes)"
    )


def test_backup_tier_nobackup_list_beats_the_weekly_list(tmp_path):
    paths = make_repo(tmp_path)
    write(
        paths["k3s_defaults"],
        """\
        k3s_longhorn_r2_volumes: []
        k3s_longhorn_weekly_volumes:
          - homelab/uptime-kuma-data
        k3s_longhorn_nobackup_volumes:
          - homelab/uptime-kuma-data
        """,
    )
    assert _jellyfin_tier(paths, _claim("uptime-kuma-data", "longhorn")).startswith(
        "no backup"
    )


def test_backup_tier_unresolvable_class_off_every_list_is_unknown_not_default(tmp_path):
    # A claim with no readable class must not fall through to a guess.
    paths = make_repo(tmp_path)
    tier = _jellyfin_tier(paths, _claim("some-other-claim"))
    assert tier.startswith("unknown")
    assert "StorageClass" in tier


def test_backup_tier_unresolvable_class_on_a_list_is_classified_by_the_list(tmp_path):
    # The lists are Longhorn's own selectors, so membership settles the tier on its own.
    paths = make_repo(tmp_path)
    assert _jellyfin_tier(paths, _claim("jellyfin-config")) == (
        "weekly -> B2 (default target)"
    )


def test_backup_tier_claimname_reference_finds_the_class_in_the_declaring_role(
    tmp_path,
):
    paths = make_repo(tmp_path)
    _declare(paths, "media-volume", _claim("media-data", "media-local"))
    _mount(paths, "jellyfin", "media-data")
    assert _row_tier(paths, "jellyfin") == "not Longhorn (media-local)"


def test_a_template_role_mount_finds_the_class_in_the_declaring_role(tmp_path):
    # maintainerr's shape: no builder, so the claimName comes from its manifest template.
    paths = make_repo(tmp_path)
    _declare(paths, "media-volume", _claim("media-data", "media-local"))
    write(
        paths["k8s_roles"] / "jellyfin" / "templates" / "deployment.yaml.j2",
        """\
        volumes:
          - persistentVolumeClaim:
              claimName: media-data
        """,
    )
    assert _row_tier(paths, "jellyfin") == "not Longhorn (media-local)"


_PAYLOAD_PVC_BUILDER = """\
SCRIPT = "\\n".join([
    "kubectl apply -f - <<YAML",
    "apiVersion: v1",
    "kind: PersistentVolumeClaim",
    "metadata:",
    "  name: ${DRILL}",
    "spec:",
    "  storageClassName: longhorn-static",
    "YAML",
])


def manifests(ctx):
    return {
        "configmap.yaml": [
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": "drill"},
                "data": {"drill.sh": SCRIPT},
            }
        ]
    }
"""


def test_a_pvc_a_configmap_payload_writes_has_no_declared_tier(tmp_path):
    # The restore drill's shape: a class that alone reads as the default group must not give
    # a claim its script names by a shell variable that tier.
    paths = make_repo(tmp_path)
    write(paths["k8s_roles"] / "jellyfin" / "builder.py", _PAYLOAD_PVC_BUILDER)
    assert _row_tier(paths, "jellyfin") == (
        "no declared tier (runtime claim named by a shell variable)"
    )
    assert claim_index(paths["k8s_roles"]) == {"${DRILL}": "longhorn-static"}


def test_the_restore_drill_reports_its_claim_with_no_declared_tier():
    """Named member, against the real tree: the shell script's PVC manifest is what the
    scanner must keep finding, so a pattern that stopped matching fails here by name."""
    pairs = claim_tiers(
        K8S_ROLES / "longhorn-restore-drill",
        k8s_namespace="homelab",
        tiers=LonghornTiers(),
    )
    assert pairs == [
        ("${DRILL}", "no declared tier (runtime claim named by a shell variable)")
    ]


def test_claim_tiers_pairs_every_claim_with_its_tier_in_mount_order(tmp_path):
    """The per-claim form `gen_role_glance.py` prints: one pair per claim, references
    first, an unresolvable name kept as written, and no de-duplication of equal tiers."""
    paths = make_repo(tmp_path)
    _declare(
        paths,
        "jellyfin",
        _claim("jellyfin-config"),
        _claim("jellyfin-cache"),
        _claim("{{ inst.claim }}", "longhorn-nobackup"),
    )
    _mount(paths, "jellyfin", "jellyfin-cache", "jellyfin-config")
    tiers = LonghornTiers(weekly=frozenset({"homelab/jellyfin-config"}))
    pairs = claim_tiers(
        paths["k8s_roles"] / "jellyfin",
        k8s_namespace="homelab",
        tiers=tiers,
        k8s_roles=paths["k8s_roles"],
    )
    assert pairs == [
        (
            "jellyfin-cache",
            "unknown (claim jellyfin-cache: StorageClass not statically resolvable)",
        ),
        ("jellyfin-config", "weekly -> B2 (default target)"),
        (
            "{{ inst.claim }}",
            "unknown (PVC present, claim name not statically resolvable: {{ inst.claim }})",
        ),
    ]


_PVC_BUILDER = """\
def manifests(ctx):
    return {
        "pvc.yaml": [
            {
                "apiVersion": "v1",
                "kind": "PersistentVolumeClaim",
                "metadata": {"name": "karma-cache"},
                "spec": {"storageClassName": "longhorn-nobackup"},
            }
        ]
    }
"""


def test_a_pvc_a_builder_writes_is_in_the_backup_catalog(tmp_path):
    """Read from the builder's render, not from the source text that spells it."""
    karma = shutil.copytree(K8S_ROLES / "karma", tmp_path / "karma")
    (karma / "builder.py").write_text(_PVC_BUILDER)
    assert claim_tiers(
        karma, k8s_namespace="homelab", tiers=LonghornTiers(), k8s_roles=tmp_path
    ) == [("karma-cache", "no backup (StorageClass longhorn-nobackup)")]
    assert claim_index(tmp_path) == {"karma-cache": "longhorn-nobackup"}


def test_claim_index_reads_the_real_tree_for_each_declaration_shape():
    """The one test here that reads the real roles, on purpose.

    Every fixture above hands the parser a shape it already matches. CLAUDE.md's rule for a
    check that finds its subject by pattern is a named member it must find: one claim per
    declaration shape the tree still uses, so a task walk that stops matching names the
    claim it lost rather than moving a count.
    """
    index = claim_index(K8S_ROLES)
    expected = {
        "media-data": "media-local",  # k8s_claims entry, media-volume
        "wg-easy-config": "longhorn",  # k8s_claims entry, wg-easy
        "zot-data": "longhorn-nobackup",  # k8s_claims entry, zot
        "${DRILL}": "longhorn-static",  # ConfigMap payload, longhorn-restore-drill
    }
    missing = {name: sc for name, sc in expected.items() if index.get(name) != sc}
    assert not missing, f"claim_index no longer resolves: {missing}"
