"""Rendered-manifest property rows whose subject is a Traefik edge object or its placement.

`test_rendered_properties.py` runs these rows beside its own. The rules for what makes a row are in
its docstring.
"""

import re
from functools import cache

from renderer.renderer_lib.prepull import required_nodes
from renderer.template_filters.service_tier import tier_entries

from lib.estate import host_vars, shared_vars
from _k8s_render import k8s_entries, pod_spec
from _property_table import Property

# Keyed on field names, never values: the render corpus stubs every secret lookup.

# A `File` suffix exempts the key (the disarm vector); a bare `key` would flag the whole corpus.
# `crowdsecLapiKey` matches only via "apikey"; `bouncerKey` is not caught. Keep that case firing.
_CREDENTIAL_FIELD = re.compile(
    r"password|passwd|secret|token|apikey|api[-_]?key|credential", re.I
)

# `secret:`, `secretName` and `secretNames` are the reference forms: the fix, not the finding.
_SECRET_REFERENCE_KEYS = frozenset({"secret", "secretName", "secretNames"})

# Maps whose KEYS are HTTP header names, where an auth header carries its credential inline.
_HEADER_MAPS = frozenset({"customRequestHeaders", "customResponseHeaders"})
_AUTH_HEADER = re.compile(
    r"^(authorization|proxy-authorization|cookie)$|[-_](token|key|secret|password|auth)$",
    re.I,
)

# The header name is a literal even where the value renders as a stub.
_MATCH_HEADER = re.compile(r"Header(?:Regexp)?\(\s*`([^`]*)`", re.I)


def _traefik_credential_findings(doc: dict) -> list[str]:
    """Dotted paths inside a traefik.io object's spec that carry a credential inline."""
    findings: list[str] = []

    def walk(node, path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                here = f"{path}.{key}"
                if (
                    key in ("basicAuth", "digestAuth")
                    and isinstance(value, dict)
                    and "users" in value
                ):
                    findings.append(f"{here}.users")
                if key in _HEADER_MAPS and isinstance(value, dict):
                    # An empty value is Traefik's form for deleting the header: no credential.
                    findings.extend(
                        f"{here}.{hdr}"
                        for hdr, sent in value.items()
                        if _AUTH_HEADER.search(str(hdr)) and sent != ""
                    )
                if key == "match" and isinstance(value, str):
                    findings.extend(
                        f"{here} Header(`{hdr}`)"
                        for hdr in _MATCH_HEADER.findall(value)
                        if _AUTH_HEADER.search(hdr)
                    )
                if (
                    _CREDENTIAL_FIELD.search(key)
                    and not key.endswith("File")
                    and key not in _SECRET_REFERENCE_KEYS
                ):
                    findings.append(here)
                walk(value, here)
        elif isinstance(node, list):
            for index, item in enumerate(node):
                walk(item, f"{path}[{index}]")

    walk(doc.get("spec"), "spec")
    return findings


def _traefik_objects(role: str, tpl: str, doc: dict):
    if str(doc.get("apiVersion", "")).partition("/")[0] == "traefik.io":
        yield f"{doc['kind']}/{role}/{doc.get('metadata', {}).get('name', '')}", doc


def _inline_credential_offence(role: str, doc: dict) -> str | None:
    findings = _traefik_credential_findings(doc)
    if not findings:
        return None
    return (
        f"carries a credential inline at {', '.join(findings)}. Put the value in a Secret and "
        "reference it: `basicAuth.secret`, a `...KeyFile` path mounted from a Secret, or a file "
        "provider carried in a Secret (k8s/roles/traefik/templates/config/livesync-gate.yml.j2)"
    )


_TRAEFIK_MUST_FIND = frozenset(
    {
        "Middleware/authelia/authelia",
        "Middleware/observability/authelia",
        "Middleware/observability/rate-limit",
        "Middleware/observability/rate-limit-proxied",
        "Middleware/karakeep/csp-karakeep",
        "Middleware/traefik/compress",
        "Middleware/traefik/crowdsec",
        "Middleware/traefik/default-headers",
        "Middleware/traefik/rate-limit",
        "Middleware/traefik/rate-limit-proxied",
        "Middleware/traefik/rate-limit-public-livesync",
        "Middleware/traefik/rate-limit-public-livesync-proxied",
        "Middleware/traefik/rate-limit-tft-assistant",
        "Middleware/traefik/rate-limit-tft-assistant-proxied",
        "TLSOption/traefik/modern",
        "TLSOption/traefik/cloudflare-origin-pull",
        "TLSOption/observability/cloudflare-origin-pull",
    }
)


@cache
def _home_critical_roles() -> frozenset[str]:
    entries = list(k8s_entries().values())
    return frozenset(e["name"] for e in tier_entries(entries, "home-critical"))


@cache
def _primary_node() -> str:
    return shared_vars()["k8s_primary_node"]


def _home_critical_workloads(role: str, tpl: str, doc: dict):
    # A DaemonSet runs on every node by design, and a Job or CronJob serves no client.
    if role in _home_critical_roles() and doc.get("kind") in {
        "Deployment",
        "StatefulSet",
    }:
        yield doc["metadata"]["name"], pod_spec(doc)


# The path K8sNodeNotReady takes from the node's state to the page.
_ALERT_PATH = frozenset({"prometheus", "alertmanager", "kube-state-metrics"})


def _alert_path_workloads(role: str, tpl: str, doc: dict):
    name = doc["metadata"].get("name")
    if (
        role == "observability"
        and doc.get("kind") == "Deployment"
        and name in _ALERT_PATH
    ):
        yield name, pod_spec(doc)


def _primary_node_offence(role: str, pod: dict) -> str | None:
    pinned = (pod.get("nodeSelector") or {}).get("kubernetes.io/hostname")
    if pinned == _primary_node():
        return None
    return (
        f"pinned to {pinned!r}, not k8s_primary_node {_primary_node()!r}; a preferred "
        "affinity does not count, because a pod rescheduled during a reboot stays put after it"
    )


# jellyfin pins its LAN address in its `service-lan.yaml`.
_METALLB_PINNED_ROLES = frozenset({"jellyfin", "mosquitto", "pihole", "traefik"})


def _metallb_annotations(role: str, tpl: str, doc: dict):
    """One subject per metallb annotation, keyed by role, so `must_find` needs an annotation."""
    if doc.get("kind") != "Service":
        return
    annotations = (doc.get("metadata") or {}).get("annotations") or {}
    for key in sorted(annotations):
        if "metallb" in key:
            yield role, {"annotation": key}


def _metallb_prefix_offence(role: str, subject: dict) -> str | None:
    if not subject["annotation"].startswith("metallb.universe.tf/"):
        return None
    return f"{subject['annotation']} uses the deprecated metallb.universe.tf/ prefix; use metallb.io/"


@cache
def _pi_ip() -> str:
    # The Pi's own literal, not `k8s_pi_client_ip`: a derivation that lost the Pi's entry resolves
    # to None without raising.
    return host_vars("daniel-pi")["server_ip"]


def _pi_push_routes(role: str, tpl: str, doc: dict):
    if tpl == "ingressroute-push.yaml" and doc.get("kind") == "IngressRoute":
        for route in doc["spec"]["routes"]:
            yield doc["metadata"]["name"], route


def _pi_push_offence(role: str, route: dict) -> str | None:
    allowed = f"ClientIP(`{_pi_ip()}/32`)"
    if allowed in route.get("match", ""):
        return None
    return f"match does not admit {allowed}, so the Pi's forwarder cannot push its logs"


@cache
def _host_ip(host: str) -> str:
    # The host's own literal, not the derived `k8s_*_client_ip`: a derivation that lost the entry
    # resolves to None, and the guard would compare the render with itself.
    return host_vars(host)["server_ip"]


def _bouncer_plugins(role: str, tpl: str, doc: dict):
    plugin = (doc.get("spec") or {}).get("plugin") or {}
    if doc.get("kind") == "Middleware" and "bouncer" in plugin:
        yield doc["metadata"]["name"], plugin["bouncer"]


def _appsec_wait_offence(role: str, bouncer: dict) -> str | None:
    wait = bouncer.get("crowdsecAppsecTimeoutMilliseconds")
    # 0 and an unset key both mean httpTimeoutSeconds, 10 s by default.
    if wait and wait <= 2000:
        return None
    return f"crowdsecAppsecTimeoutMilliseconds is {wait!r}, not 1 to 2000"


# Named so the row fails `subject gone` if either stops rendering.
_BRIDGE_ROUTES = frozenset({"loki-homelab-monitoring"})


def _bridge_routes(role: str, tpl: str, doc: dict):
    name = doc.get("metadata", {}).get("name")
    if doc.get("kind") == "IngressRoute" and name in _BRIDGE_ROUTES:
        for route in doc["spec"]["routes"]:
            yield name, route


def _bridge_offence(role: str, route: dict) -> str | None:
    allowed = f"ClientIP(`{_host_ip('daniel-server')}/32`)"
    if allowed in route.get("match", ""):
        return None
    return f"match does not admit {allowed}, daniel-server's own address"


def _host_route_endpoints(role: str, tpl: str, doc: dict):
    if doc.get("kind") == "EndpointSlice" and doc["metadata"]["name"] == f"{role}-host":
        yield doc["metadata"]["name"], doc


def _host_route_endpoint_offence(role: str, doc: dict) -> str | None:
    addresses = [a for e in doc.get("endpoints", []) for a in e.get("addresses", [])]
    if addresses == [_host_ip("daniel-box")]:
        return None
    return (
        f"addresses are {addresses}, not daniel-box's {_host_ip('daniel-box')}, where "
        f"the {role} daemon listens"
    )


def _pods_admitted_to_the_pi5(role: str, tpl: str, doc: dict):
    pod = pod_spec(doc)
    if any(t.get("key") == "homelab/host" for t in pod.get("tolerations") or []):
        yield doc["metadata"]["name"], pod


def _requires_the_pi5_offence(role: str, pod: dict) -> str | None:
    if "daniel-pi5" not in required_nodes(pod):
        return None
    return "requires daniel-pi5, so its rollout stays unfinished while the Pi is off"


def _homepage_host_routes(role: str, tpl: str, doc: dict):
    if role == "homepage" and doc.get("kind") == "IngressRoute":
        yield doc["metadata"]["name"], doc


def _sticky_offence(role: str, doc: dict) -> str | None:
    services = [s for r in doc["spec"]["routes"] for s in r["services"]]
    if services and all((s.get("sticky") or {}).get("cookie") for s in services):
        return None
    return (
        "a service has no sticky cookie, so one browser alternates between the copies"
    )


EDGE_PROPERTIES = (
    Property(
        name="traefik-crds-carry-no-inline-credential",
        reason=(
            'The readonly ServiceAccount holds `resources: ["*"]` on the traefik.io group '
            "(k8s/roles/cluster-base/builder.py:readonly_rbac) while Secrets are withheld. So a "
            "credential written into a Middleware or an IngressRoute is readable by anything "
            "holding the readonly kubeconfig, and the Secret it should have lived in is not. "
            "The row keys on field and header NAMES, never on values, because the render stubs "
            "every secret lookup. The one value it reads is an empty header value, which "
            "deletes the header and so carries nothing."
        ),
        select=_traefik_objects,
        offence=_inline_credential_offence,
        # Each red fixture is the inline form of something the live tree does correctly.
        red=("traefik", {"spec": {"plugin": {"bouncer": {"crowdsecLapiKey": "stub"}}}}),
        more_red=(
            ("traefik", {"spec": {"basicAuth": {"users": ["admin:$apr1$stub"]}}}),
            (
                "traefik",
                {
                    "spec": {
                        "headers": {
                            "customRequestHeaders": {"Authorization": "Bearer stub"}
                        }
                    }
                },
            ),
            (
                "traefik",
                {
                    "spec": {
                        "routes": [
                            {
                                "match": "Host(`a.example.com`) && "
                                "Header(`X-Livesync-Token`, `stub`)"
                            }
                        ]
                    }
                },
            ),
        ),
        # The indirections that are the fix, plus ordinary header work.
        green=(
            "traefik",
            {
                "spec": {
                    "plugin": {
                        "bouncer": {"crowdsecLapiKeyFile": "/run/crowdsec/lapi_key"}
                    }
                }
            },
        ),
        more_green=(
            ("traefik", {"spec": {"basicAuth": {"secret": "traefik-basic-auth"}}}),
            (
                "traefik",
                {
                    "spec": {
                        "clientAuth": {
                            "secretNames": ["cloudflare-origin-pull-ca"],
                            "clientAuthType": "RequireAndVerifyClientCert",
                        }
                    }
                },
            ),
            (
                "traefik",
                {
                    "spec": {
                        "headers": {
                            "customRequestHeaders": {"X-Forwarded-Proto": "https"},
                            "customResponseHeaders": {
                                "Content-Security-Policy": "default-src 'self'"
                            },
                        }
                    }
                },
            ),
            (
                "jupyterlab",
                {"spec": {"headers": {"customRequestHeaders": {"Authorization": ""}}}},
            ),
            (
                "traefik",
                {
                    "spec": {
                        "routes": [
                            {"match": "Host(`a.example.com`) && PathPrefix(`/api`)"}
                        ]
                    }
                },
            ),
        ),
        # 107 traefik.io objects render: 80 IngressRoutes, 22 Middlewares, 5 TLSOptions.
        min_matches=95,
        must_find=_TRAEFIK_MUST_FIND,
    ),
    Property(
        name="alert-path-pinned-to-the-primary-node",
        reason=(
            "K8sNodeNotReady says that daniel-server is off, and kube-state-metrics, Prometheus "
            "and Alertmanager carry it. A pod with a Longhorn volume stays on a dead node until "
            "an operator force-deletes it, so one of them on daniel-server silences the alert."
        ),
        select=_alert_path_workloads,
        offence=_primary_node_offence,
        red=("observability", {"affinity": {"nodeAffinity": {}}}),
        green=(
            "observability",
            {"nodeSelector": {"kubernetes.io/hostname": "daniel-box"}},
        ),
        must_find=_ALERT_PATH,
    ),
    Property(
        name="home-critical-workloads-pinned-to-the-vip-node",
        reason=(
            "Traefik, pihole and mosquitto run on the node that announces their MetalLB VIPs, "
            "so the house already goes down with that node. The rest of a home-critical "
            "entry's workloads are pinned there too (#3452): HA and authelia on daniel-server "
            "made a second node whose loss broke SSO and home automation. The selector reads "
            "`tier` on containers_list entries, so a newly tiered role joins without an edit "
            "here. The DECIDED marker in the home-assistant Deployment template has the "
            "trade-off."
        ),
        select=_home_critical_workloads,
        offence=_primary_node_offence,
        red=("home-assistant", {"affinity": {"nodeAffinity": {}}}),
        green=(
            "home-assistant",
            {"nodeSelector": {"kubernetes.io/hostname": "daniel-box"}},
        ),
        more_red=(
            (
                "home-assistant",
                {"nodeSelector": {"kubernetes.io/hostname": "daniel-server"}},
            ),
        ),
        must_find=frozenset(
            {
                "traefik",
                "pihole",
                "pihole-2",
                "mosquitto",
                "authelia",
                "authelia-redis",
                "crowdsec",
                "zigbee2mqtt",
                "home-assistant",
            }
        ),
    ),
    Property(
        name="no-pod-requires-daniel-pi5",
        reason=(
            "Flux and land.sh wait for every replica, so a pod that can run on daniel-pi5 alone "
            "holds each deploy while the Pi is off. A pod that tolerates the Pi's taint prefers "
            "the node, and starts on another one without it."
        ),
        select=_pods_admitted_to_the_pi5,
        offence=_requires_the_pi5_offence,
        red=("homepage", {"nodeSelector": {"kubernetes.io/hostname": "daniel-pi5"}}),
        green=("homepage", {"tolerations": [{"key": "homelab/host"}]}),
        must_find=frozenset({"homepage"}),
    ),
    Property(
        name="homepage-routes-keep-a-browser-on-one-copy",
        reason=(
            "Homepage's /api/hash includes the pod's start time, and the page reloads whenever "
            "the hash changes. Without a sticky cookie Traefik alternates between the two "
            "copies, and an open dashboard keeps reloading."
        ),
        select=_homepage_host_routes,
        offence=_sticky_offence,
        red=("homepage", {"spec": {"routes": [{"services": [{"name": "homepage"}]}]}}),
        green=(
            "homepage",
            {
                "spec": {
                    "routes": [{"services": [{"sticky": {"cookie": {"secure": True}}}]}]
                }
            },
        ),
        must_find=frozenset({"homepage", "homepage-public"}),
    ),
    Property(
        name="metallb-service-annotations-use-metallb-io",
        reason=(
            "Service annotations moved to metallb.io/ in MetalLB v0.15, and universe.tf/ is "
            "deprecated. v0.16.0 reads both prefixes (controller/service.go "
            "valueForAnnotation, metallb.io winning) but emits a `deprecatedAnnotation` Warning "
            "Event per Service on every reconcile for the old one. Kubernetes accepts any "
            "annotation key and MetalLB ignores one it does not recognise, so a wrong prefix is "
            "silent: the Service gets an address from the auto-assign pool instead of the pinned "
            "one, and the deploy is green. The row reads the rendered Services (#3209), so a "
            "comment naming the old prefix is not credited as an annotation. "
            "test_k8s_manifests_metallb.py ties the metallb role's k3s_metallb_version pin to v0.15 or later."
        ),
        select=_metallb_annotations,
        offence=_metallb_prefix_offence,
        red=("traefik", {"annotation": "metallb.universe.tf/loadBalancerIPs"}),
        green=("traefik", {"annotation": "metallb.io/loadBalancerIPs"}),
        must_find=_METALLB_PINNED_ROLES,
    ),
    Property(
        name="pi-push-route-admits-the-pi",
        reason=(
            "loki-homelab's push route allows daniel-pi by source address, built from "
            "k8s_pi_client_ip. That variable derives from the Pi's server_ip through hostvars "
            "(#3719), and a hostvars without the Pi's entry renders `None/32` with every "
            "validator green. The row compares against the Pi's own host_vars literal."
        ),
        select=_pi_push_routes,
        offence=_pi_push_offence,
        red=("loki-homelab", {"match": "Host(`x`) && ClientIP(`None/32`)"}),
        green=("loki-homelab", {"match": f"Host(`x`) && ClientIP(`{_pi_ip()}/32`)"}),
        must_find=frozenset({"loki-homelab-push-monitoring"}),
    ),
    Property(
        name="bridge-grant-admits-daniel-server",
        reason=(
            "monitoring_route() prepends a ClientIP grant built from k8s_bridge_client_ip, which "
            "derives from daniel-server's server_ip through hostvars (#4063). A hostvars without "
            "daniel-server's entry renders `None/32` with every validator green. The row "
            "compares against daniel-server's own host_vars literal."
        ),
        select=_bridge_routes,
        offence=_bridge_offence,
        red=("ical-proxy", {"match": "Host(`x`) && (ClientIP(`None/32`))"}),
        green=(
            "ical-proxy",
            {"match": f"Host(`x`) && (ClientIP(`{_host_ip('daniel-server')}/32`))"},
        ),
        must_find=_BRIDGE_ROUTES,
    ),
    Property(
        name="host-route-endpoint-is-daniel-box",
        reason=(
            "A host-backed route's EndpointSlice (scripts/renderer/builders/edge.py:host_service) names the "
            "host running its daemon through k8s_node_client_ip, which derives from "
            "daniel-box's server_ip through hostvars (#4063). A lost hostvars entry renders the "
            "address `None`, and the slice still parses. The row compares against daniel-box's "
            "own host_vars literal."
        ),
        select=_host_route_endpoints,
        offence=_host_route_endpoint_offence,
        red=("deploy-ui", {"endpoints": [{"addresses": ["None"]}]}),
        green=(
            "deploy-ui",
            {"endpoints": [{"addresses": [_host_ip("daniel-box")]}]},
        ),
        more_red=(("deploy-ui", {"endpoints": [{"addresses": ["10.0.0.1"]}]}),),
        must_find=frozenset({"deploy-ui-host", "tft-dev-host"}),
    ),
    Property(
        name="each-appsec-check-waits-at-most-two-seconds",
        reason=(
            "Every request on the https entrypoint waits for its AppSec answer, so the bouncer "
            "bounds that wait. The plugin ignores a key it does not know, so the row reads the "
            "exact name."
        ),
        select=_bouncer_plugins,
        offence=_appsec_wait_offence,
        red=("traefik", {"crowdsecAppsecEnabled": True}),
        green=("traefik", {"crowdsecAppsecTimeoutMilliseconds": 2000}),
        more_red=(
            ("traefik", {"crowdsecAppsecTimeoutMilliseconds": 0}),
            ("traefik", {"crowdsecAppsecTimeoutMilliseconds": 10000}),
        ),
        must_find=frozenset({"crowdsec"}),
    ),
)
