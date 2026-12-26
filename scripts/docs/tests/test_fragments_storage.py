"""Tests for the snapshot, Longhorn volume and deadman-grace fragments.

The renderers are pinned against literals the test supplies. The readers are pinned twice: a
fixture tree shows each one accepting and rejecting, and the real tree shows each still finds
the members it must. The include wiring is `test_gen_doc_fragments.py`'s job.
"""

from docs.fragments_lib import fragments_storage as s


def test_the_real_tree_keeps_its_known_opt_ins_and_excludes_the_comment_only_roles():
    found = s.snapshot_optin()
    assert {"home-assistant", "code-server", "karakeep"} <= set(found)
    assert found["code-server"] == ["code-server-config", "code-server-workspace"]
    assert "observability" not in found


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
