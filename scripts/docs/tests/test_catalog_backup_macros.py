"""Claims the arr roles mount through their builders' shared shape, read against the real tree.

Run: uv run pytest scripts/docs/tests/test_catalog_backup_macros.py
"""

from docs.catalog_lib.catalog_backup import claim_names
from docs.catalog_lib.catalog_model import K8S_ROLES


def test_the_arr_roles_still_report_the_media_claim_they_mount_through_the_macro():
    """Named members, against the real tree: radarr and sonarr mount `media-data` only through
    their builders' shared shape. A scanner that stopped following it would drop the claim
    from that role's At-a-glance block and from the catalogue."""
    for role in ("radarr", "sonarr"):
        names = claim_names(K8S_ROLES / role)
        assert names == [f"{role}-config", "media-data"], names
