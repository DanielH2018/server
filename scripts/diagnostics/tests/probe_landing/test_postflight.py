#!/usr/bin/env python3
"""Tests for postflight.py — the docs/recovery/after-the-first-deploy.md verifier.

The point of the script is that each step on that page fails SILENTLY in production, so the
thing worth testing is that a bad response is reported as FAIL rather than passing
through. HTTP is injected out, so these are hermetic.

Run: uv run pytest scripts/diagnostics/tests/probe_landing/test_postflight.py
"""

import json
import re
import socket

import pytest


from diagnostics import postflight
from lib import observability


def resolve_services(monkeypatch, resolve):
    """Answer every ClusterIP lookup with `resolve(name, cluster)`."""
    monkeypatch.setattr(postflight.cluster_ip, "resolve_service_ip", resolve)


@pytest.fixture(autouse=True)
def stub_host(monkeypatch):
    """Every workload resolves, and every secret decrypts to a placeholder.

    The host is daniel-box, the node postflight runs on: `host_cluster()` derives the cluster
    from the hostname, and a CI runner's is in no known cluster.
    """
    monkeypatch.setattr(socket, "gethostname", lambda: "daniel-box")
    resolve_services(monkeypatch, lambda name, cluster: "10.0.0.1")
    stub_secrets(monkeypatch)
    monkeypatch.setattr(postflight.core, "ha_base", lambda: "https://ha.test")
    place_app(monkeypatch, None)
    monkeypatch.setattr(
        observability,
        "k8s_endpoint",
        lambda h: (f"https://{h}.test", f"{h}.test:443:10.0.0.240"),
    )


def respond(monkeypatch, status, body=""):
    """Stub `core.get_status()`. `status` may instead be a callable for a per-URL reply.

    One patch point for both shapes on purpose: a second `monkeypatch.setattr(postflight.core,
    "get_status", ...)` elsewhere in this file is the same seam patched twice, and the repo
    ratchets on that count.
    """
    reply = status if callable(status) else lambda *a, **kw: (status, body)
    monkeypatch.setattr(postflight.core, "get_status", reply)


def stub_secrets(monkeypatch, absent=None):
    """Every secret decrypts to a placeholder except `absent`."""
    monkeypatch.setattr(
        postflight, "secret", lambda n: ("" if n == absent else f"<{n}>", "")
    )


def place_app(monkeypatch, node):
    """Each app's pod is on `node`, or on this host for None."""
    monkeypatch.setattr(postflight.arr, "curl_host", lambda app: node)


def _alert_plane(monkeypatch, up, watchdog):
    """Run check_alert_plane against `up{job="alertmanager"}` and Watchdog result vectors."""

    def reply(url, *a, **kw):
        result = watchdog if "Watchdog" in url else up
        return 200, json.dumps({"data": {"result": result}})

    respond(monkeypatch, reply)
    return postflight.check_alert_plane()


def test_alert_plane_with_alertmanager_up_and_watchdog_firing_is_clean(monkeypatch):
    status, detail = _alert_plane(
        monkeypatch, [{"value": [0, "1"]}], [{"value": [0, "1"]}]
    )
    assert status == postflight.OK
    assert "Watchdog firing" in detail


def test_alert_plane_without_the_watchdog_is_flagged(monkeypatch):
    """An empty ALERTS is also what a dead rule evaluator returns."""
    status, detail = _alert_plane(monkeypatch, [{"value": [0, "1"]}], [])
    assert status == postflight.FAIL
    assert "Watchdog is not firing" in detail


def test_alert_plane_with_alertmanager_unscraped_is_flagged(monkeypatch):
    status, detail = _alert_plane(monkeypatch, [], [{"value": [0, "1"]}])
    assert status == postflight.FAIL
    assert "does not reach Alertmanager" in detail


def test_alert_plane_with_prometheus_not_answering_is_flagged(monkeypatch):
    respond(monkeypatch, 502)
    status, detail = postflight.check_alert_plane()
    assert status == postflight.FAIL
    assert "query returned 502" in detail


def _arr():
    return postflight.check_arr_key("prowlarr")


def _ha():
    return postflight.check_ha_token("claude_ha_token")


_authelia = postflight.check_authelia
FAIL, SKIP = postflight.FAIL, postflight.SKIP


@pytest.mark.parametrize(
    ("check", "status", "result", "phrase"),
    [
        pytest.param(_arr, 401, FAIL, "prowlarr_api_key", id="arr-refuses-the-key"),
        pytest.param(_arr, 0, SKIP, "unreachable", id="arr-on-the-other-node"),
        pytest.param(_ha, 401, FAIL, "re-mint", id="ha-refuses-the-token"),
        pytest.param(_ha, 403, FAIL, "re-mint", id="ha-forbids-the-token"),
        pytest.param(_ha, 0, FAIL, "token not checked", id="ha-unreachable"),
        pytest.param(_ha, 502, FAIL, "token not checked", id="ha-erroring"),
        pytest.param(_authelia, 503, FAIL, "not serving", id="authelia-erroring"),
        pytest.param(_authelia, 0, SKIP, "unreachable", id="authelia-unreachable"),
        pytest.param(_authelia, 302, SKIP, "forward-auth", id="authelia-portal"),
    ],
)
def test_a_credential_check_reads_a_response_status(
    monkeypatch, check, status, result, phrase
):
    """Status 0 (curl failed) and a 302 (Authelia answered) say nothing about the credential.

    Blaming the key for either sends someone to rotate a working one.
    """
    respond(monkeypatch, status)
    got, detail = check()
    assert got == result
    assert phrase in detail
    assert result == FAIL or not re.search("api_key|not serving", detail)


def test_the_arr_key_check_asks_the_service_from_the_node_holding_its_pod_is_clean(
    monkeypatch,
):
    """No *arr fence admits a host request that crosses nodes, so the curl moves instead."""
    place_app(monkeypatch, "daniel-server")
    seen = []

    def record(url, header=None, timeout=None, resolve=None, host=None):
        seen.append((url, resolve, host))
        return 200, "{}"

    respond(monkeypatch, record)
    assert postflight.check_arr_key("sonarr")[0] == postflight.OK
    # The Service name, not the bare ClusterIP: Allowed Hosts answers 400 to an IP as Host.
    name = "sonarr.homelab.svc.cluster.local:8989"
    assert seen == [
        (f"http://{name}/api/v3/system/status", f"{name}:10.0.0.1", "daniel-server")
    ]


@pytest.mark.parametrize(
    ("answer", "raised"),
    [
        ('Error from server (NotFound): services "sonarr" not found', postflight.Skip),
        ("Unable to connect to the server: i/o timeout", RuntimeError),
    ],
    ids=["no-service", "failed-read"],
)
def test_only_a_service_that_does_not_exist_skips(monkeypatch, answer, raised):
    def refuse(name, cluster):
        raise observability.Unreadable(f"kubectl get service {name} failed: {answer}")

    resolve_services(monkeypatch, refuse)
    with pytest.raises(raised, match="kubectl get service sonarr failed"):
        postflight.service_ip("sonarr")


def test_authelia_oidc_material_is_checked_on_a_node_it_cannot_reach(monkeypatch):
    """The SOPS read needs no network, so the unreachable arm must not skip past it."""
    respond(monkeypatch, 0, "curl: (7) Failed to connect")
    stub_secrets(monkeypatch, absent="authelia_oidc_hmac_secret")
    status, detail = postflight.check_authelia()
    assert status == postflight.FAIL
    assert "authelia_oidc_hmac_secret" in detail


def test_the_route_hostname_comes_from_inventory_not_the_service_name():
    """Authelia's route is `auth`, and a pin aimed at `authelia.local.<domain>` reaches nothing.

    Non-vacuity: this asserts the two named services whose hostname does and does not differ
    from the service name, so the lookup silently returning its argument — an empty
    containers_list, a renamed key — fails here rather than passing on the fallback.
    """
    assert postflight.route_host("authelia") == "auth"
    assert postflight.route_host("jellyfin") == "jellyfin"


def test_an_unanswered_clusterip_falls_back_to_the_traefik_route(monkeypatch):
    """Postflight runs on daniel-box only, so a pod on daniel-server had no asker.

    The ClusterIP answers only a caller on the pod's own node — each workload's NetworkPolicy
    admits pod selectors and no ipBlock for the node — which made the Authelia check structurally SKIP rather
    than ever reporting. The route reaches either node.
    """
    seen = []

    def answer(url, header=None, timeout=observability.DEFAULT_TIMEOUT, resolve=None):
        seen.append((url, resolve))
        if resolve and resolve.endswith(":10.0.0.1"):  # the ClusterIP attempt
            return 0, "curl: (7) Failed to connect"
        return 200, json.dumps({"status": "OK"})

    respond(monkeypatch, answer)
    status, detail = postflight.check_authelia()
    assert status == postflight.OK
    assert "healthy (OK)" in detail
    # The fallback went to the route name with a --resolve pin, not to the ClusterIP again.
    assert seen[-1] == ("https://auth.test/api/health", "auth.test:443:10.0.0.240")
