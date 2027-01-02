"""Every `storageClassName: longhorn` PVC is routed to a backup tier.

A `longhorn`-class PVC in none of the three routing lists is labelled by the `longhorn-reconcile`
role's `files/longhorn_reconcile.py` into recurring group `default`, daily backups against the
weekly-only policy in `docs/adr/background/longhorn-backup-tiering.md`.
`test_longhorn_storageclass.py::test_every_routed_volume_is_a_real_pvc` checks the list -> PVC
direction.

The class check is exact, because `longhorn-nobackup` is a separate StorageClass whose PVCs opt out
of the backup plane. The namespace comes off the rendered PVC.

Run: uv run pytest tests/longhorn/test_every_longhorn_pvc_has_a_tier.py
"""

from renderer.template_filters.longhorn_groups import resolved_tier_lists
from _helpers import load_defaults
from _k8s_render import rendered_docs
from lib.repo_paths import LONGHORN_RECONCILE_ROLE

_LONGHORN_CLASS = "longhorn"

_ROUTING_LISTS = (
    "k3s_longhorn_r2_volumes",
    "k3s_longhorn_weekly_volumes",
    "k3s_longhorn_nobackup_volumes",
)

_KNOWN_LONGHORN_PVCS = frozenset(
    {
        "homelab/jellyfin-config",  # k8s_claims, weekly tier
        "homelab/sonarr-config",  # k8s_claims, weekly tier
        "homelab/traefik-acme",  # k8s_claims, R2 tier
        "homelab/crowdsec-db",  # k8s_claims, nobackup tier
    }
)


def _rendered_longhorn_pvcs() -> set[tuple[str, str]]:
    """`(role, namespace/name)` for every PVC a role renders directly, on the `longhorn` class.

    Covers roles that own their PVC manifest (the observability claims) and the claims
    `k8s_claims` renders (traefik-acme, the pihole pair, ...).
    Namespace is read off the rendered document, never assumed.
    """
    found = set()
    for role, _tpl, doc in rendered_docs():
        if doc.get("kind") != "PersistentVolumeClaim":
            continue
        metadata = doc.get("metadata") or {}
        name = metadata.get("name")
        namespace = metadata.get("namespace")
        storage_class = (doc.get("spec") or {}).get("storageClassName")
        if (
            isinstance(name, str)
            and isinstance(namespace, str)
            and storage_class == _LONGHORN_CLASS
        ):
            found.add((role, f"{namespace}/{name}"))
    return found


def longhorn_pvcs_by_role() -> dict[str, set[str]]:
    """The `namespace/name` PVCs on storageClassName EXACTLY `longhorn`, by declaring role."""
    pairs = _rendered_longhorn_pvcs()
    by_role: dict[str, set[str]] = {}
    for role, pvc in pairs:
        by_role.setdefault(role, set()).add(pvc)
    return by_role


def _longhorn_class_pvcs() -> set[str]:
    """Every `namespace/name` PVC declared with storageClassName EXACTLY `longhorn`."""
    return set().union(*longhorn_pvcs_by_role().values())


def _uncovered(declared: set[str], lists: dict[str, set[str]]) -> set[str]:
    """`declared` PVCs that appear in none of `lists`'s value sets."""
    covered: set[str] = set()
    for entries in lists.values():
        covered |= entries
    return declared - covered


def test_every_longhorn_pvc_has_a_tier():
    defaults = resolved_tier_lists(load_defaults(LONGHORN_RECONCILE_ROLE))
    lists = {name: set(defaults.get(name) or []) for name in _ROUTING_LISTS}
    declared = _longhorn_class_pvcs()
    missing = _KNOWN_LONGHORN_PVCS - declared
    assert not missing, f"the census no longer finds {sorted(missing)}"
    uncovered = _uncovered(declared, lists)
    assert not uncovered, (
        "these PVCs are on storageClassName: longhorn but appear in none of "
        f"{_ROUTING_LISTS} — an unrouted longhorn-class volume defaults to daily backups "
        "on B2 at retain 14 (the longhorn-reconcile role's files/longhorn_reconcile.py), against "
        f"the weekly-only policy in docs/adr/background/longhorn-backup-tiering.md: {sorted(uncovered)}"
    )


def test_an_unrouted_pvc_is_named_in_the_failure():
    """Red-proof pair for test_every_longhorn_pvc_has_a_tier: a fixture PVC in no list must
    surface by name, not get silently swallowed by the coverage check.
    """
    lists = {
        "k3s_longhorn_weekly_volumes": {"homelab/sonarr-config"},
        "k3s_longhorn_r2_volumes": {"homelab/traefik-acme"},
        "k3s_longhorn_nobackup_volumes": {"homelab/crowdsec-db"},
    }
    declared = {
        "homelab/sonarr-config",
        "homelab/traefik-acme",
        "homelab/crowdsec-db",
        "homelab/mystery-data",
    }
    assert _uncovered(declared, lists) == {"homelab/mystery-data"}


def backed_up_off_longhorn(classes: dict[str, str], backed_up: set[str]) -> set[str]:
    """Backed-up claims whose class is not `longhorn`.

    `classes` maps `namespace/name` to its storageClassName. longhorn-reconcile stops its run on
    a listed claim of class `longhorn-nobackup`, and leaves a claim of any other class alone.
    """
    return {
        pvc for pvc in backed_up if pvc in classes and classes[pvc] != _LONGHORN_CLASS
    }


def test_every_backed_up_claim_is_on_longhorn():
    tiers = resolved_tier_lists(load_defaults(LONGHORN_RECONCILE_ROLE))
    backed_up = set(tiers["k3s_longhorn_weekly_volumes"]) | set(
        tiers["k3s_longhorn_r2_volumes"]
    )
    classes = {
        f"{doc['metadata'].get('namespace')}/{doc['metadata']['name']}": doc[
            "spec"
        ].get("storageClassName")
        for _role, _tpl, doc in rendered_docs()
        if doc.get("kind") == "PersistentVolumeClaim"
    }
    assert "homelab/livesync-data" in classes, sorted(classes)
    stranded = backed_up_off_longhorn(classes, backed_up)
    assert not stranded, (
        f"{sorted(stranded)} sit on a backup tier list but not on storageClassName "
        "`longhorn`, so longhorn-reconcile never backs them up. Recreate the claim on "
        "`longhorn` before it takes a list entry (docs/adr/background/longhorn-backup-tiering.md, "
        "*Moving `livesync-data` onto the weekly tier*)"
    )


def test_a_listed_claim_off_longhorn_is_flagged():
    classes = {"homelab/a-data": "longhorn-nobackup", "homelab/c-data": "longhorn"}
    backed_up = {"homelab/a-data", "homelab/c-data"}
    assert backed_up_off_longhorn(classes, backed_up) == {"homelab/a-data"}
