"""Tests for the Claims line of a k8s role's "At a glance" block: each claim and its tier.

The tier comes from
`catalog_backup.claim_tiers` over the longhorn-reconcile role's tier lists, so each test moves a
claim between lists and checks the line moves with it.
"""

from docs import gen_role_glance as g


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
