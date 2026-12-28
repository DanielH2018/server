"""Tests for the snapshot, Longhorn volume and deadman-grace fragments."""

from docs.fragments_lib import fragments_storage as s


def test_the_real_tree_keeps_its_known_opt_ins():
    found = s.snapshot_optin()
    assert {"home-assistant", "tft-assistant", "karakeep"} <= set(found)
    assert found["tft-assistant"] == ["tft-assistant-data", "tft-assistant-keep"]


def test_the_volume_table_maps_each_tier_and_names_the_weekday():
    body = s.render_volume_shards(
        r2=["homelab/authelia-config"],
        weekly={"homelab/n8n-files": 5, "homelab/n8n-data": 0},
        nobackup=["homelab/crowdsec-db"],
        namespace="homelab",
    )
    assert body.splitlines()[2:] == [
        "| `authelia-config` | Daily | R2 | every day |",
        "| `n8n-data` | Weekly | B2 | Sunday |",
        "| `n8n-files` | Weekly | B2 | Friday |",
        "| `crowdsec-db` | None | — | — |",
    ]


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
