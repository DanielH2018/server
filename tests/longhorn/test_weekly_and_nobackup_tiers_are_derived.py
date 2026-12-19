"""The weekly and no-backup Longhorn tiers derive from containers_list entries.

`k3s_longhorn_weekly_volumes` and `k3s_longhorn_nobackup_volumes` were hand lists in the k3s
role's defaults. A weekly volume's weekday was its index mod 7 in its list. Each entry now
declares `weekly_backup_claims` (claim to shard) and `no_backup_claims`, read by
`template_filters/longhorn_groups.py`. These tests pin the derivation to the lists it replaced,
so the migration moved no volume to another weekday. A shard that later moves on purpose
edits the table below in the same change.

Run: uv run pytest tests/longhorn/test_weekly_and_nobackup_tiers_are_derived.py
"""

import pytest

from _helpers import load_defaults
from lib.repo_paths import LONGHORN_RECONCILE_ROLE
from lib.guard_jinja_env import FilterError, repo_filters
from lib.service_tiers import resolved_tier_lists

# Each volume of the hand-written weekly list, with its index mod 7 in that list.
_REPLACED_WEEKLY = {
    "homelab/code-server-workspace": 0,
    "homelab/valheim-config": 2,
    "homelab/karakeep-data": 3,
    "homelab/prowlarr-config": 4,
    "homelab/freshrss-config": 5,
    "homelab/sonarr-config": 6,
    "homelab/n8n-data": 0,
    "homelab/radarr-config": 2,
    "homelab/qbittorrent-config": 4,
    "homelab/bazarr-config": 5,
    "homelab/scrutiny-web-config": 6,
    "homelab/valheim-stats-data": 1,
    "homelab/navidrome-data": 3,
    "homelab/tft-assistant-keep": 3,
    "homelab/wg-easy-config": 4,
    "homelab/n8n-files": 5,
    "homelab/pi-peer-backup-data": 6,
    "homelab/lidarr-backups": 6,
    "homelab/livesync-data": 0,
    "homelab/maintainerr-data": 1,
    "homelab/qui-config": 4,
    "homelab/jupyterlab-work": 1,
}

_REPLACED_NOBACKUP = frozenset(
    {
        "homelab/scrutiny-influxdb-data",
        "homelab/jellyfin-config",
        "homelab/lidarr-config",
        "homelab/crowdsec-db",
        "homelab/code-server-config",
        "homelab/slskd-config",
        "homelab/vault-mcp-vault",
        "homelab/vault-mcp-db",
        "homelab/sports-db-data",
        "homelab/sports-db-data-19",
    }
)


@pytest.mark.parametrize(
    ("key", "filter_name"),
    [
        ("k3s_longhorn_weekly_volumes", "longhorn_weekly_claims"),
        ("k3s_longhorn_nobackup_volumes", "longhorn_nobackup_claims"),
    ],
)
def test_the_role_default_is_the_derivation_not_a_list(key, filter_name):
    raw = load_defaults(LONGHORN_RECONCILE_ROLE)[key]
    assert isinstance(raw, str) and filter_name in raw, raw


def test_no_weekly_volume_changed_its_weekday():
    derived = resolved_tier_lists(load_defaults(LONGHORN_RECONCILE_ROLE))[
        "k3s_longhorn_weekly_volumes"
    ]
    assert derived == _REPLACED_WEEKLY


def test_the_nobackup_set_is_the_list_it_replaced():
    derived = resolved_tier_lists(load_defaults(LONGHORN_RECONCILE_ROLE))[
        "k3s_longhorn_nobackup_volumes"
    ]
    assert len(derived) == len(set(derived)), derived
    assert set(derived) == _REPLACED_NOBACKUP


# ── error shape ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("backup_group_label", ("no-such-group",)),
        ("weekly_backup_group", (9,)),
        ("weekly_backup_shard", ("ns/absent", {})),
        ("longhorn_weekly_claims", ([{"weekly_backup_claims": {"data": 9}}], "ns")),
        (
            "longhorn_weekly_claims",
            (
                [
                    {"weekly_backup_claims": {"data": 1}},
                    {"weekly_backup_claims": {"data": 2}},
                ],
                "ns",
            ),
        ),
        ("longhorn_backup_name", ("no_such_key",)),
    ],
    ids=[
        "unknown-group",
        "shard-out-of-range",
        "not-weekly",
        "claim-shard-out-of-range",
        "claim-declared-twice",
        "unknown-name",
    ],
)
def test_a_refusal_is_a_filter_error_named_for_its_filter(name, args):
    """A render failure names the filter that refused, through the filter Ansible calls."""
    with pytest.raises(FilterError) as caught:
        repo_filters()[name](*args)
    assert str(caught.value).startswith(f"{name}: "), str(caught.value)
