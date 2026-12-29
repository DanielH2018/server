"""Grafana runs only the plugins its image carries.

A plugin copy under the plugins path on the `grafana-data` volume loads in place of the image's
copy. Two settings together keep the volume's copies out, and with either one missing Grafana
still starts and still draws every board, on plugins no pull request reviewed.
"""

import pytest
from _k8s_render import rendered_role_docs

PLUGINS = "/var/lib/grafana/plugins"


@pytest.fixture(scope="module")
def grafana_pod():
    return next(
        doc["spec"]["template"]["spec"]
        for _role, _name, doc in rendered_role_docs("observability")
        if doc.get("kind") == "Deployment" and doc["metadata"]["name"] == "grafana"
    )


def test_grafana_downloads_no_plugin_at_start(grafana_pod):
    env = {e["name"]: e.get("value") for e in grafana_pod["containers"][0]["env"]}
    assert env["GF_PLUGINS_PREINSTALL_DISABLED"] == "true"


def test_a_plugin_copy_on_the_volume_is_gone_before_grafana_starts(grafana_pod):
    clears = [
        c
        for c in grafana_pod["initContainers"]
        if c["command"] == ["rm", "-rf", PLUGINS]
    ]
    assert len(clears) == 1
    server = {
        m["mountPath"]: m["name"] for m in grafana_pod["containers"][0]["volumeMounts"]
    }
    clear = {m["mountPath"]: m["name"] for m in clears[0]["volumeMounts"]}
    assert clear["/var/lib/grafana"] == server["/var/lib/grafana"]


def test_grafana_asks_for_no_plugin_versions(grafana_pod):
    env = {e["name"]: e.get("value") for e in grafana_pod["containers"][0]["env"]}
    assert env["GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES"] == "false"
