"""Unit tests for template_filters/homepage_tiles.py.

`homepage_widget: true` on a containers_list entry both opens the entry's fence to homepage
(`netpol_callers`) and is how homepage's tile list builds a ClusterIP widget URL
(`homepage_widget_url`). Refusing an unflagged entry keeps the two halves equal. That
the fences actually render the derived callers is test_netpol_from.py's job.

The filter guards only the URLs written through it. A tile that hand-writes
`http://jellyfin.{{ k8s_namespace }}.svc.cluster.local:8096` bypasses it, so the census at the
end of this module walks the RENDERED tile list. Every URL dialling a Service in this
namespace, by FQDN or by bare name, must name an entry carrying the key. A URL naming another
namespace (Headlamp's Prometheus query) is out of scope: its fence is cross-namespace and
bespoke.

Run: uv run pytest tests/services/homepage/test_homepage_tiles_filter.py
"""

import re

import pytest

from _homepage_config import config_urls, namespace
from _k8s_render import host_context
from renderer.template_filters.homepage_tiles import (
    caller_fences,
    homepage_widget_url,
    netpol_callers,
)

ENTRIES = [
    {"name": "sonarr", "hostname": "sonarr", "port": 8989, "homepage_widget": True},
    {"name": "jellyfin", "hostname": "jellyfin", "port": 8096},
]


def test_netpol_callers_adds_homepage_for_a_widget_entry():
    entry = {"name": "radarr", "netpol_from": ["traefik"], "homepage_widget": True}
    assert netpol_callers(entry) == ["traefik", "homepage"]


def test_netpol_callers_leaves_an_unflagged_entry_alone():
    assert netpol_callers({"name": "radarr", "netpol_from": ["traefik"]}) == ["traefik"]
    assert netpol_callers({"name": "jellyfin"}) == []


@pytest.mark.parametrize("own", [True, False], ids=["role", "netpol-baseline"])
def test_each_fence_of_an_entry_has_one_owner(own):
    entry = {
        "name": "karakeep",
        "port": 3000,
        "netpol_from": ["freshrss"],
        "netpol_role_owned": own,
        "netpol_fences": [
            {"app": "karakeep-chrome", "port": 9222, "from": ["karakeep"]},
            {"app": "meili", "port": 7700, "from": ["karakeep"], "role_owned": True},
        ],
    }
    role = [("meili", 7700, ["karakeep"])]
    shared = [("karakeep-chrome", 9222, ["karakeep"])]
    entrys_own = [("karakeep", 3000, ["freshrss"])]
    assert caller_fences(entry, role_owned=True) == (entrys_own if own else []) + role
    assert (
        caller_fences(entry, role_owned=False) == ([] if own else entrys_own) + shared
    )


def test_widget_url_refuses_an_entry_without_the_key():
    """The rejecting half: without the key the fence does not admit homepage."""
    with pytest.raises(ValueError, match="homepage_widget"):
        homepage_widget_url(ENTRIES, "jellyfin", "homelab")


# Targets the census must find. Named, because a reshaped URL drops out of a pattern silently.
KNOWN_TARGETS = frozenset({"karma", "ical-proxy"})

# http://<svc>[.<ns>[.svc[.cluster.local]]]:<port>
CLUSTER_URL = re.compile(
    r"^http://([a-z0-9-]+)(?:\.([a-z0-9-]+)(?:\.svc(?:\.cluster\.local)?)?)?:\d+(?:/|$)"
)


def in_namespace_targets(urls: set[str], ns: str) -> set[str]:
    """Service names the URLs dial in namespace `ns`, by FQDN or by bare name."""
    targets = set()
    for url in urls:
        m = CLUSTER_URL.match(url)
        if m and m.group(2) in (None, ns):
            targets.add(m.group(1))
    return targets


def unadmitted_targets(targets: set[str], entries: list[dict]) -> set[str]:
    """Targets whose entry does not carry `homepage_widget`."""
    flagged = {e["name"] for e in entries if e.get("homepage_widget")}
    return targets - flagged


def test_every_in_namespace_widget_target_admits_homepage():
    targets = in_namespace_targets(config_urls(), namespace())
    assert unadmitted_targets(targets, host_context()["services"]) == set()
    assert KNOWN_TARGETS <= targets


def test_a_hand_written_url_to_an_unflagged_entry_is_flagged():
    """The rejecting half: the bypass the filter cannot see."""
    urls = {
        "http://jellyfin.homelab.svc.cluster.local:8096",
        "http://sonarr.homelab.svc.cluster.local:8989",
        "http://navidrome:4533/rest",
        "http://prometheus.observability.svc.cluster.local:9090/api/v1/query",
        "https://karakeep.local.example.com",
    }
    targets = in_namespace_targets(urls, "homelab")
    assert targets == {"jellyfin", "sonarr", "navidrome"}
    assert unadmitted_targets(targets, ENTRIES) == {"jellyfin", "navidrome"}
