"""The deploy orderings a doc states are declared as `depends_on` in `k8s/services.yml`.

The renderer derives the traefik, authelia and applies-last edges
(`scripts/renderer/tests/bundle/test_renderer_bundle_ordering.py`). No rendered object carries an
edge below, so an entry that drops its `depends_on` loses the order and renders green.

Run: uv run pytest tests/deploy/test_deploy_order.py
"""

import pytest

from lib.render_guard import k8s_services
from lib.repo_paths import K8S_SERVICES

# (before, after), mapped to the doc that states the order.
DOCUMENTED_ORDERINGS = {
    ("mosquitto", "zigbee2mqtt"): "k8s/roles/mosquitto/CLAUDE.md",
    ("media-volume", "sonarr"): "k8s/roles/media-volume/CLAUDE.md",
    ("media-volume", "qbittorrent"): "k8s/roles/media-volume/CLAUDE.md",
    ("media-volume", "radarr"): "k8s/roles/media-volume/CLAUDE.md",
    ("media-volume", "jellyfin"): "k8s/roles/media-volume/CLAUDE.md",
    ("media-volume", "navidrome"): "k8s/roles/media-volume/CLAUDE.md",
    ("media-volume", "lidarr"): "k8s/roles/media-volume/CLAUDE.md",
    ("media-volume", "slskd"): "k8s/roles/media-volume/CLAUDE.md",
    ("loki-homelab", "game-stats"): "k8s/roles/game-stats/CLAUDE.md",
    ("sonarr", "configarr"): ".claude/skills/new-k8s-service/SKILL.md",
    ("radarr", "configarr"): ".claude/skills/new-k8s-service/SKILL.md",
    ("dri-device-plugin", "jellyfin"): "k8s/roles/jellyfin/CLAUDE.md",
    ("pihole", "pihole-exporter"): "k8s/roles/pihole-exporter/CLAUDE.md",
    ("crowdsec", "traefik"): "k8s/roles/crowdsec/CLAUDE.md",
    ("traefik-crds", "traefik"): "k8s/roles/traefik-crds/CLAUDE.md",
    ("traefik", "livesync"): "k8s/roles/livesync/CLAUDE.md",
}


@pytest.mark.parametrize(
    ("before", "after"), sorted(DOCUMENTED_ORDERINGS), ids=lambda s: s
)
def test_a_documented_ordering_is_declared_on_the_entry(before, after):
    # fact: k8s/roles/mosquitto/CLAUDE.md#At a glance
    # fact: k8s/roles/media-volume/CLAUDE.md#At a glance
    # fact: k8s/roles/game-stats/CLAUDE.md#At a glance
    entries = {entry["name"]: entry for entry in k8s_services(K8S_SERVICES)}
    assert before in entries[after].get("depends_on", []), (
        f"{after}'s containers_list entry declares no `depends_on: [{before}]`; "
        f"{DOCUMENTED_ORDERINGS[(before, after)]} says it must."
    )
