#!/usr/bin/env python3
"""Verify the post-deploy setup that Ansible can't do (docs/recovery/host-bring-up.md §9).

Every step in §9 lives in an app's own database, and most of them fail SILENTLY —
the container stays healthy while the feature behind it does nothing. This script
exercises each one against the live host and exits non-zero naming the README item
that still needs a human.

    uv run python scripts/diagnostics/postflight.py

Read-only. Credentials come from SOPS and are handed to curl via `--config -` on
stdin, never argv, so they never reach `ps` or shell history (same guard as probe.py).
A check whose container isn't deployed here reports SKIP, not a failure — the Pi runs
almost none of these.
"""

import argparse
import json
import socket
import sys


from diagnostics.probe_lib import core
from lib import observability
from lib import obs_api
from diagnostics.probe_lib import arr
from diagnostics.probe_lib import health_docker
from diagnostics.probe_lib import ha
from lib.cli_help import ArgumentParser
from lib.json_types import JsonValue
from lib import k8s_roles
from lib.kubectl import cluster_for_host

OK, FAIL, SKIP = "OK", "FAIL", "SKIP"


class Skip(Exception):
    """This host doesn't run the service, so the README item doesn't apply to it."""


def host_cluster() -> str:
    """The cluster this host is a node of, named for every kubectl read below.

    Derived from the hostname rather than taken as a flag: postflight is a host script, so the
    cluster it should read about is the one it stands in. A kubectl read that took
    `lib.kubectl`'s default (`prod`) would be correct on daniel-box and raise `WrongCluster`
    on daniel-stage.

    Raises:
        Skip: the host is a node of no known cluster (the Pi), so there is nothing here to
            read with kubectl and the check does not apply.
    """
    hostname = socket.gethostname()
    cluster = cluster_for_host(hostname)
    if cluster is None:
        raise Skip(
            f"{hostname} is a node of no known cluster — no kubectl to read from here"
        )
    return cluster


def service_ip(name: str) -> str:
    """The workload's k8s Service ClusterIP.

    Raises:
        Skip: the Service does not exist, or this host is a node of no known cluster.
        RuntimeError: any other failed read. `resolve_service_ip` raises a SystemExit, which
            the runner does not catch.
    """
    try:
        return health_docker.resolve_service_ip(name, host_cluster())
    except SystemExit as exc:
        if "(NotFound)" in str(exc):
            raise Skip(str(exc)) from exc
        raise RuntimeError(str(exc)) from exc


def secret(name: str) -> tuple[str, str]:
    try:
        value = core.sops_extract(name)
    except SystemExit as exc:
        return "", str(exc)
    return value, ""


def route_host(service: str) -> str:
    """`service`'s Traefik route hostname, read from containers_list.

    NOT the service name. Authelia answers on `auth` — that name is the OIDC issuer Jellyfin's
    SSO plugin points at, so it cannot be renamed to match the Service. Read from inventory
    rather than listed here, because a literal map would keep pinning a hostname that moved and
    the resulting `--resolve` would be silently wrong.
    """
    entry = k8s_roles.k8s_entries().get(service) or {}
    return entry.get("hostname") or service


def get_via_service(
    service: str, path: str, port: int, header: str | None = None
) -> tuple[int, str]:
    """GET `path` on `service`, ClusterIP first and its Traefik route as the fallback.

    The ClusterIP is one hop with no TLS and no edge, so it stays the fast path. It only answers
    a caller on the node the pod is scheduled on, though: each workload's NetworkPolicy admits
    specific pod selectors and no ipBlock for the node. postflight runs on daniel-box and
    nowhere else, so without this fallback every check below would be structurally SKIP whenever
    its pod sat on daniel-server — a check that never runs rather than a false alarm. The route
    reaches either node, pinned to the MetalLB ingress VIP because this host's resolver does not
    answer `.local` names with the cluster edge.

    Returns (status, body). status 0 means curl failed on BOTH paths — then the pod really is
    unreachable from here. Raises Skip when there is no Service at all, which means the
    workload is not deployed on this cluster.
    """
    host, pin = health_docker.service_name_pin(service, port, service_ip(service))
    status, body = core.get_status(f"http://{host}:{port}{path}", header, resolve=pin)
    if status:
        return status, body
    base, pin = observability.k8s_endpoint(route_host(service))
    return core.get_status(f"{base}{path}", header, resolve=pin)


def _forward_auth_intercepted(app: str, status: int) -> tuple[str, str]:
    """A 3xx from the route is Authelia, not the app — so it says nothing about the credential.

    A gated route puts the forward-auth middleware ahead of the backend, and the
    redirect fires there: the app never sees the request. Reporting it as `HTTP 302 — the key
    doesn't match` would send someone to rotate a key that is fine, which is strictly worse
    than the SKIP this replaces. Keyed on the response rather than on the inventory flag, so it
    still holds if a service gains or drops `auth_exempt` later.

    The *arr monitoring routes carry no forward-auth and admit daniel-box as well as
    daniel-server, so a 3xx from one of those three means the request missed that route's
    PathPrefix and fell through to the app's own Authelia'd route — check `ARR_MONITORED_PATH`
    against the role's `ingressroute-monitoring.yaml.j2`.
    """
    return SKIP, (
        f"{app}'s route answered HTTP {status} — Authelia forward-auth intercepted it, so the "
        f"app never saw the request; credential unverifiable from this host"
    )


# §9.1: the alert plane, read through Prometheus.


def _cluster_prom_query(promql: str) -> tuple[int, str]:
    """Query the cluster Prometheus through its LAN query route.

    VIP-pinned — this host's resolver bypasses the LAN DNS, so the name alone does not reach
    the cluster edge.
    """
    base, pin = observability.prom_endpoint()
    return core.get_status(obs_api.prom_query_url(base, promql), resolve=pin)


def _instant(promql: str) -> list[JsonValue] | str:
    """The result vector of `promql`, or a string saying why the query failed."""
    status, body = _cluster_prom_query(promql)
    if status != 200:
        return f"cluster prometheus query returned {status}"
    return json.loads(body).get("data", {}).get("result", [])


def check_alert_plane() -> tuple[str, str]:
    """§9.1 — Prometheus scrapes Alertmanager, and rule evaluation fires the Watchdog.

    An empty `ALERTS` is what a healthy estate and a dead rule evaluator both return, so the
    Watchdog, which always fires, is what tells them apart. `up{job="alertmanager"}` is the
    delivery half: a firing rule nothing receives pages no one.
    """
    up = _instant('up{job="alertmanager"} == 1')
    if isinstance(up, str):
        return FAIL, up
    if not up:
        return (
            FAIL,
            'Prometheus does not reach Alertmanager (up{job="alertmanager"} != 1)',
        )
    watchdog = _instant('ALERTS{alertname="Watchdog",alertstate="firing"}')
    if isinstance(watchdog, str):
        return FAIL, watchdog
    if not watchdog:
        return (
            FAIL,
            "Watchdog is not firing — rule evaluation is down, so no alert can fire",
        )
    return OK, f"{len(up)} Alertmanager target(s) up, Watchdog firing"


# A fresh *arr generates its own key, so the SOPS value is wrong until pasted in and every consumer
# 401s.


def _unreachable(app: str, detail: str) -> tuple[str, str]:
    """A ClusterIP that does not answer the host is a placement fact, not a bad credential.

    `core.get_status()` returns status 0 when curl itself failed. Reporting that as "the key doesn't
    match" sends someone to rotate a key that is fine. Each *arr's NetworkPolicy admits specific pod
    selectors and no ipBlock for the node, so a host-originated GET only reaches an app scheduled on
    THIS node.

    This is the LAST resort rather than the first: `get_via_service` tries the service's Traefik
    route before a caller gets here, so reaching this means neither the ClusterIP nor the edge
    answered.
    """
    return SKIP, f"{app} unreachable from this host (pod on another node?) — {detail}"


# `/api/<ver>/system/status` is on no route's PathPrefix, so the fallback would 302 into Authelia.
# This is the path each `-monitoring` IngressRoute admits.
ARR_MONITORED_PATH = {
    "sonarr": "/api/v3/queue",
    "radarr": "/api/v3/queue",
    "prowlarr": "/api/v1/indexer",
}


def check_arr_key(app: str) -> tuple[str, str]:
    """§9.3 — verify ``app``'s SOPS-held API key authenticates against its own instance.

    Args:
        app: The *arr app name (``sonarr``, ``radarr`` or ``prowlarr``), used both as the
            secret name prefix and to select the path in ``ARR_MONITORED_PATH``.
    """
    key, err = secret(f"{app}_api_key")
    if not key:
        return FAIL, err
    status, body = get_via_service(
        app,
        ARR_MONITORED_PATH[app],
        arr.ARR_PORTS[app],
        arr.arr_curl_config(key),
    )
    if status == 200:
        return OK, f"{app}_api_key authenticates"
    if status == 0:
        return _unreachable(app, body or "curl failed")
    if 300 <= status < 400:
        return _forward_auth_intercepted(app, status)
    return FAIL, f"HTTP {status} — {app}_api_key doesn't match the app's own key"


def check_jellyfin_key() -> tuple[str, str]:
    """§9.3 — verify the SOPS-held ``jellyfin_api_key`` authenticates against Jellyfin."""
    key, err = secret("jellyfin_api_key")
    if not key:
        return FAIL, err
    # Jellyfin 12 disables the legacy X-Emby-Token header; this form works on 10.11 too.
    status, body = get_via_service(
        "jellyfin",
        "/System/Info",
        8096,
        f'header = "Authorization: MediaBrowser Token=\\"{key}\\""\n',
    )
    if status == 200:
        return OK, "jellyfin_api_key authenticates"
    if status == 0:
        return _unreachable("jellyfin", body or "curl failed")
    if 300 <= status < 400:
        return _forward_auth_intercepted("jellyfin", status)
    return (
        FAIL,
        f"HTTP {status} — mint the key in Jellyfin and `secret.py set jellyfin_api_key`",
    )


# Four consumers each hold their own token; one bad token silently disables just that consumer.

HA_TOKENS = [
    "monitor_bridge_ha_token",
    "homepage_ha_token",
    "prometheus_ha_token",
    "claude_ha_token",
]


def check_ha_token(name: str) -> tuple[str, str]:
    """§9.4 — verify one Home Assistant long-lived token still authenticates.

    Args:
        name: The SOPS secret name of the token to check (one of ``HA_TOKENS``).
    """
    token, err = secret(name)
    if not token:
        return FAIL, err
    status, _ = core.get_status(
        ha.ha_get_url(core.ha_base(), ""), ha.ha_curl_config(token)
    )
    if status == 200:
        return OK, "token accepted"
    if status in (401, 403):
        return FAIL, f"HTTP {status} — re-mint under Profile → Security"
    if status == 0 or status >= 500:
        return FAIL, "Home Assistant did not answer, token not checked"
    return FAIL, f"HTTP {status} — not a verdict on the token, token not checked"


# The role asserts the OIDC material exists, not that the running instance came up with it.


def check_authelia() -> tuple[str, str]:
    """§9.5 — verify Authelia is serving and its OIDC secrets are present.

    The OIDC material is read from SOPS first, so it is still checked even when the network
    half cannot run: it needs no network at all.

    The reachability half goes through `get_via_service`, so the portal is asked on either
    node. Its own IngressRoute carries no forward-auth — gating the login page behind the
    login page is a redirect loop — so `/api/health` on `auth.local.<domain>` reaches the
    backend and returns Authelia's own `{"status":"OK"}`. From daniel-box with the pod on
    daniel-server it answers HTTP 200.

    A status of 0 means curl itself failed on both paths, which is the placement fact
    `_unreachable` describes for the *arr checks — not an outage. Reporting it as "Authelia
    is not serving" would be a false alarm on the fleet's most load-bearing service
    whenever the run was on the node Authelia is not on.
    """
    missing = [
        name
        for name in (
            "authelia_oidc_hmac_secret",
            "authelia_client_password_hash",
            "authelia_oidc_rsa_key_content",
        )
        if not secret(name)[0]
    ]
    if missing:
        return FAIL, "missing OIDC material: " + ", ".join(missing)
    status, body = get_via_service("authelia", "/api/health", 9091)
    if status == 0:
        return _unreachable("authelia", body or "curl failed")
    if 300 <= status < 400:
        return _forward_auth_intercepted("authelia", status)
    if status != 200:
        return FAIL, f"HTTP {status} — Authelia is not serving"
    return OK, f"healthy ({json.loads(body).get('status', '?')}), OIDC material present"


# 9.6 was removed; the numbering stays so §9.x keeps matching docs/recovery/host-bring-up.md.

CHECKS = [
    ("9.1", "Alert plane (Alertmanager scraped, Watchdog firing)", check_alert_plane),
    *[
        ("9.3", f"{app} API key", (lambda a: lambda: check_arr_key(a))(app))
        for app in ("sonarr", "radarr", "prowlarr")
    ],
    ("9.3", "jellyfin API key", check_jellyfin_key),
    *[("9.4", name, (lambda n: lambda: check_ha_token(n))(name)) for name in HA_TOKENS],
    ("9.5", "Authelia", check_authelia),
]


def build_parser() -> ArgumentParser:
    """The parser that makes `--help` free.

    No arguments beyond the implicit `-h/--help`: the no-argument invocation is the whole
    interface and stays byte-identical. The parser exists because CLAUDE.md prescribes `uv
    run python scripts/<dir>/<name>.py --help` as the way to verify a moved or new entry
    point, and without it that check would run the LIVE sweep — several SOPS decrypts and
    ~15 authenticated requests to production services — while reading as a passing `--help`.
    """
    return ArgumentParser(
        prog="postflight.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )


def main(argv: list[str] | None = None) -> int:
    """Run every §9 check, print a line for each FAIL or SKIP, and exit non-zero on any FAIL.

    An OK check prints no line of its own; the closing lines count it and the skipped ones.

    A check that raises is caught and reported as FAIL rather than aborting the run, so
    one broken check never hides the checks after it.

    The parse comes FIRST, before any check runs: `--help` must exit before the first SOPS
    decrypt, which is the whole point of the parser.
    """
    build_parser().parse_args(argv)
    failures = passed = skipped = 0
    width = max(len(name) for _, name, _ in CHECKS)
    for item, name, check in CHECKS:
        try:
            status, detail = check()
        except Skip as exc:
            status, detail = SKIP, str(exc)
        except Exception as exc:  # a check must never mask the checks after it
            status, detail = FAIL, f"{type(exc).__name__}: {exc}"
        failures += status == FAIL
        passed += status == OK
        skipped += status == SKIP
        if status != OK:
            print(f"[{status:4}] §{item}  {name:<{width}}  {detail}")
    print(f"{passed} of {len(CHECKS)} §9 checks OK.")
    if skipped:
        print(f"{skipped} §9 check(s) skipped, so not verified.")

    if failures:
        print(
            f"\n{failures} post-deploy step(s) still need a human — see docs/recovery/host-bring-up.md §9.",
            file=sys.stderr,
        )
        return 1
    if not skipped:
        print("\nAll §9 post-deploy steps verified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
