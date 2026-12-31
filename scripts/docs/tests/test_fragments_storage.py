"""Tests for the snapshot, Longhorn volume and deadman-grace fragments."""

from docs.fragments_lib import fragments_storage as s


def test_the_real_tree_keeps_its_known_opt_ins():
    found = s.snapshot_optin()
    assert {"home-assistant", "tft-assistant", "karakeep"} <= set(found)
    assert found["tft-assistant"] == ["tft-assistant-data", "tft-assistant-keep"]


def test_the_volume_table_maps_each_tier_and_names_the_weekday():
    body = s.render_volume_shards(
        r2=["homelab/authelia-config"],
        weekly={"homelab/freshrss-config": 5, "homelab/n8n-data": 0},
        nobackup=["homelab/crowdsec-db"],
        namespace="homelab",
    )
    assert body.splitlines()[2:] == [
        "| `authelia-config` | Daily | R2 | every day |",
        "| `n8n-data` | Weekly | B2 | Sunday |",
        "| `freshrss-config` | Weekly | B2 | Friday |",
        "| `crowdsec-db` | None | — | — |",
    ]


def test_a_claim_on_the_nobackup_class_is_named_once_beside_the_listed_ones():
    assert s.nobackup_volumes(
        ["homelab/slskd-config", "homelab/crowdsec-db"],
        {
            "slskd-config": "longhorn-nobackup",
            "pihole-etc": "longhorn-nobackup",
            "crowdsec-db": "longhorn",
            "sonarr-config": "longhorn",
            "media-data": "media-local",
        },
        "homelab",
    ) == ["homelab/slskd-config", "homelab/crowdsec-db", "pihole-etc"]


def test_the_grace_table_has_a_row_per_slug():
    body = s.render_deadman_graces(
        [
            {"slug": "alertmanager-watchdog", "kind": "simple", "grace": 1200},
            {"slug": "etcd-snapshot-offbox", "kind": "cron", "grace": 3600},
        ]
    )
    assert body.splitlines()[2:] == [
        "| `alertmanager-watchdog` | Simple | 20 minutes |",
        "| `etcd-snapshot-offbox` | Cron | 1 hour |",
    ]
