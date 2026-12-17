"""The *arr apps render an Allowed Hosts list that names every caller, and probes it admits.

Bazarr keeps its list on its PVC, so only its probes render here.

The app answers 400 to a Host outside the list, so a name dropped from it fails that caller
quietly, and an httpGet probe sent with the kubelet's default Host (the pod IP) fails the
rollout.
"""

from _k8s_render import rendered_docs

FILTERED = {
    "sonarr": {
        "sonarr",
        "sonarr.homelab",
        "sonarr.homelab.svc",
        "sonarr.homelab.svc.cluster.local",
        "sonarr.local.daniel-hunter.com",
        "sonarr.daniel-hunter.com",
        "10.43.114.186",
    },
    "radarr": {
        "radarr",
        "radarr.homelab",
        "radarr.homelab.svc",
        "radarr.homelab.svc.cluster.local",
        "radarr.local.daniel-hunter.com",
        "radarr.daniel-hunter.com",
    },
    "lidarr": {
        "lidarr",
        "lidarr.homelab",
        "lidarr.homelab.svc",
        "lidarr.homelab.svc.cluster.local",
        "lidarr.local.daniel-hunter.com",
        "lidarr.daniel-hunter.com",
    },
    "prowlarr": {
        "prowlarr",
        "prowlarr.homelab",
        "prowlarr.homelab.svc",
        "prowlarr.homelab.svc.cluster.local",
        "prowlarr.local.daniel-hunter.com",
    },
}
APPS = {*FILTERED, "bazarr"}
PROBES = ("startupProbe", "readinessProbe", "livenessProbe")


def app_containers():
    """{app: its main container} for the Deployments of `APPS`."""
    found = {}
    for _role, _tpl, doc in rendered_docs():
        name = doc.get("metadata", {}).get("name")
        if doc.get("kind") == "Deployment" and name in APPS:
            spec = doc["spec"]["template"]["spec"]
            found[name] = next(c for c in spec["containers"] if c["name"] == name)
    assert set(found) == APPS, f"rendered: {sorted(found)}"
    return found


def allowed_hosts(container, app):
    env = {e["name"]: e.get("value") for e in container.get("env", [])}
    value = env.get(f"{app.upper()}__SERVER__ALLOWEDHOSTS")
    return None if value is None else set(value.split(","))


def probe_hosts(container):
    """{probe: the Host header it sends, or None} for each httpGet probe."""
    hosts = {}
    for probe in PROBES:
        if get := container.get(probe, {}).get("httpGet"):
            headers = {h["name"]: h["value"] for h in get.get("httpHeaders", [])}
            hosts[probe] = headers.get("Host")
    return hosts


def test_the_filtered_apps_admit_every_name_their_callers_use():
    containers = app_containers()
    for app, expected in FILTERED.items():
        assert allowed_hosts(containers[app], app) == expected, app


def test_every_probe_of_a_filtered_app_sends_an_admitted_host():
    containers = app_containers()
    for app in sorted(APPS):
        hosts = probe_hosts(containers[app])
        assert hosts, f"{app} has no httpGet probe"
        assert set(hosts.values()) == {"localhost"}, f"{app}: {hosts}"
