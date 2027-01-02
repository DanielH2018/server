"""`k3s_longhorn_r2_volumes` is derived from the containers_list entries.

The daily R2 tier is every `backup_claims` volume of an entry whose tier is `home-edge` or
`home-automation`, then every entry's `r2_backup_claims`, computed by
`template_filters/longhorn_groups.py`.

Run: uv run pytest tests/longhorn/test_r2_tier_is_derived.py
"""

import pytest

from _helpers import load_defaults
from _k8s_render import k8s_entries
from renderer.template_filters.longhorn_groups import resolved_tier_lists
from renderer.template_filters.longhorn_groups import R2_TIER, longhorn_r2_claims
from renderer.template_filters.service_tier import tier_entries
from test_every_longhorn_pvc_has_a_tier import longhorn_pvcs_by_role
from lib.repo_paths import LONGHORN_RECONCILE_ROLE


def test_backup_claims_are_the_tiered_roles_backed_up_longhorn_pvcs():
    """Each tiered entry's claims equal its role's `longhorn`-class PVCs, less the no-backup list.

    A claim its role does not render routes nothing, and a backed-up PVC the entry omits falls
    to the weekly-or-unrouted path; both read as a converged cluster.
    """
    nobackup = set(
        resolved_tier_lists(load_defaults(LONGHORN_RECONCILE_ROLE))[
            "k3s_longhorn_nobackup_volumes"
        ]
    )
    by_role = longhorn_pvcs_by_role()
    mismatched = {}
    for entry in tier_entries(list(k8s_entries().values()), R2_TIER):
        declared = set(longhorn_r2_claims([entry], "homelab"))
        rendered = by_role.get(entry["name"], set()) - nobackup
        if declared != rendered:
            mismatched[entry["name"]] = (sorted(declared), sorted(rendered))
    assert not mismatched, f"backup_claims (declared, rendered): {mismatched}"


def test_an_untiered_entry_joins_by_its_r2_backup_claims_alone():
    entries = [
        {"name": "a", "tier": "home-edge", "backup_claims": ["a-config"]},
        {"name": "b", "backup_claims": ["b-config"]},
        {"name": "w", "r2_backup_claims": ["w-db"]},
    ]
    assert longhorn_r2_claims(entries, "homelab") == [
        "homelab/a-config",
        "homelab/w-db",
    ]


def test_a_claim_declared_twice_is_refused():
    entries = [
        {"name": "a", "tier": "home-edge", "backup_claims": ["a-config"]},
        {"name": "a2", "r2_backup_claims": ["a-config"]},
    ]
    with pytest.raises(ValueError, match="homelab/a-config is declared twice"):
        longhorn_r2_claims(entries, "homelab")
