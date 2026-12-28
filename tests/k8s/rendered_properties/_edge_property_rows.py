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
        "Middleware/traefik/rate-limit-login",
        "Middleware/traefik/rate-limit-login-proxied",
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


@cache
def _host_ip(host: str) -> str:
    # The host's own literal, not the derived `k8s_*_client_ip`: a derivation that lost the entry
    # resolves to None, and the guard would compare the render with itself.
    return host_vars(host)["server_ip"]


# IngressRoute to the host its ClientIP match admits.
_ADMITTED_HOST = {
    "loki-homelab-push-monitoring": "daniel-pi0",
}


def _hostvars_addresses(role: str, tpl: str, doc: dict):
    name = doc.get("metadata", {}).get("name")
    kind = doc.get("kind")
    if (kind == "IngressRoute" and name in _ADMITTED_HOST) or (
        kind == "EndpointSlice" and name == f"{role}-host"
    ):
        yield name, doc


def _hostvars_address_offence(role: str, doc: dict) -> str | None:
    if doc["kind"] == "EndpointSlice":
        found = [a for e in doc.get("endpoints", []) for a in e.get("addresses", [])]
        want = [_host_ip("daniel-box")]
        return None if found == want else f"addresses are {found}, not {want}"
    allowed = f"ClientIP(`{_host_ip(_ADMITTED_HOST[doc['metadata']['name']])}/32`)"
    if all(allowed in r.get("match", "") for r in doc["spec"]["routes"]):
        return None
    return f"a route's match does not admit {allowed}"


def _admitting(address: str) -> dict:
    return {
        "kind": "IngressRoute",
        "metadata": {"name": "loki-homelab-push-monitoring"},
        "spec": {"routes": [{"match": f"Host(`x`) && ClientIP(`{address}/32`)"}]},
    }


def _host_slice(address: str) -> dict:
    return {"kind": "EndpointSlice", "endpoints": [{"addresses": [address]}]}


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


def _metrics_ticker_offence(role: str, bouncer: dict) -> str | None:
    interval = bouncer.get("metricsUpdateIntervalSeconds")
    return None if interval == 0 else f"metricsUpdateIntervalSeconds is {interval!r}"


def _outage_wait_offence(role: str, bouncer: dict) -> str | None:
    wait = bouncer.get("updateMaxFailure")
    # An unset key means 0. The two alerts on a CrowdSec outage page within about 11 minutes.
    if wait and 15 <= wait <= 60:
        return None
    return f"updateMaxFailure is {wait!r}, not 15 to 60"


def _pods_admitted_to_the_pi5(role: str, tpl: str, doc: dict):
    pod = pod_spec(doc)
    if any(t.get("key") == "homelab/host" for t in pod.get("tolerations") or []):
        yield doc["metadata"]["name"], pod


def _requires_the_pi5_offence(role: str, pod: dict) -> str | None:
    if "daniel-pi5" not in required_nodes(pod):
        return None
    return "requires daniel-pi5, so its rollout stays unfinished while the Pi is off"


# Sources that load or send nothing on another host.
_OWN_PAGE_SOURCES = frozenset({"'self'", "'none'", "'unsafe-inline'", "data:", "blob:"})


def _artifacts_edge(role: str, tpl: str, doc: dict):
    if role == "artifacts" and doc.get("kind") in ("IngressRoute", "Middleware"):
        yield doc["metadata"]["name"], doc


def _policy_directives(middleware: dict) -> dict[str, list[str]]:
    """Directive name -> its sources, from the policy a headers Middleware sets."""
    headers = middleware["spec"]["headers"]["customResponseHeaders"]
    policy = headers.get("Content-Security-Policy", "")
    return {p.split()[0]: p.split()[1:] for p in policy.split(";") if p.split()}


def _own_host_policy_offence(role: str, doc: dict) -> str | None:
    spec = doc["spec"]
    if doc["kind"] == "IngressRoute":
        for route in spec["routes"]:
            if {"name": "csp-artifacts"} not in route.get("middlewares", []):
                return f"the route {route['match']} does not carry csp-artifacts"
        return None
    directives = _policy_directives(doc)
    missing = {"default-src", "base-uri", "form-action"} - directives.keys()
    if missing:
        return f"the policy sets no {', '.join(sorted(missing))}"
    others = sorted({s for v in directives.values() for s in v} - _OWN_PAGE_SOURCES)
    return f"the policy admits {', '.join(others)}" if others else None


def _karakeep_stored_files(role: str, tpl: str, doc: dict):
    name = doc["metadata"]["name"]
    if role == "karakeep" and name in ("karakeep-assets", "csp-karakeep-assets"):
        yield name, doc


def _stored_file_policy_offence(role: str, doc: dict) -> str | None:
    if doc["kind"] == "IngressRoute":
        wanted = ["rate-limit", "authelia", "csp-karakeep-assets"]
        for route in doc["spec"]["routes"]:
            names = [m["name"] for m in route.get("middlewares", [])]
            if names != wanted:
                return f"the route {route['match']} carries {names}, not {wanted}"
        return None
    directives = _policy_directives(doc)
    if "sandbox" in directives:
        return "the policy sets sandbox, which can blank a PDF or a video"
    open_ = [
        d
        for d in ("script-src", "connect-src", "form-action")
        if directives.get(d) != ["'none'"]
    ]
    return f"the policy does not set {', '.join(open_)} to 'none'" if open_ else None


def _csp(policy: str) -> dict:
    return {
        "kind": "Middleware",
        "spec": {
            "headers": {
                "customResponseHeaders": {"Content-Security-Policy": policy},
            }
        },
    }


def _route(*middlewares: str) -> dict:
    names = [{"name": m} for m in middlewares]
    return {
        "kind": "IngressRoute",
        "spec": {"routes": [{"match": "Host(`x`)", "middlewares": names}]},
    }


def _disk_backed_seed_offence(role: str, pod: dict) -> str | None:
    volumes = {v["name"]: v for v in pod.get("volumes") or []}
    for container in [*(pod.get("initContainers") or []), *pod["containers"]]:
        mounted = [volumes[m["name"]] for m in container.get("volumeMounts") or []]
        if not any("secret" in v for v in mounted):
            continue
        for v in mounted:
            if "emptyDir" in v and v["emptyDir"].get("medium") != "Memory":
                return f"{container['name']} writes {v['name']}, which is not memory"
    return None


def _seeding_pod(empty_dir: dict) -> dict:
    mounts = [{"name": "secret"}, {"name": "live"}]
    return {
        "initContainers": [{"name": "seed", "volumeMounts": mounts}],
        "containers": [],
        "volumes": [
            {"name": "secret", "secret": {"secretName": "x"}},
            {"name": "live", "emptyDir": empty_dir},
        ],
    }


EDGE_PROPERTIES = (
    Property(
        name="artifacts-pages-load-and-send-on-their-own-host",
        reason=(
            "The reports the artifacts host serves are self-contained, so both of its "
            "routes send a Content-Security-Policy that keeps each page's requests, forms "
            "and loads on that host."
        ),
        select=_artifacts_edge,
        offence=_own_host_policy_offence,
        red=("artifacts", _route("rate-limit", "authelia")),
        green=("artifacts", _route("rate-limit", "authelia", "csp-artifacts")),
        more_red=(
            ("artifacts", _csp("base-uri 'self'; form-action 'self'")),
            ("artifacts", _csp("default-src 'self'; form-action 'self'")),
            ("artifacts", _csp("default-src 'self'; base-uri 'self'")),
            (
                "artifacts",
                _csp(
                    "default-src 'self'; img-src https:; base-uri 'self'; "
                    "form-action 'self'"
                ),
            ),
        ),
        more_green=(
            (
                "artifacts",
                _csp(
                    "default-src 'self' data:; object-src 'none'; base-uri 'self'; "
                    "form-action 'self'"
                ),
            ),
        ),
        must_find=frozenset({"artifacts", "artifacts-public", "csp-artifacts"}),
    ),
    Property(
        name="karakeep-stored-files-get-a-policy-with-no-script",
        reason=(
            "A file Karakeep stores is a document to look at. Its `.local.` route keeps the "
            "rate limit and the sign-in and sends a policy with no script, no request and no "
            "form. It has no sandbox, which can blank a PDF or a video."
        ),
        select=_karakeep_stored_files,
        offence=_stored_file_policy_offence,
        red=("karakeep", _route("rate-limit", "authelia", "csp-karakeep")),
        green=("karakeep", _route("rate-limit", "authelia", "csp-karakeep-assets")),
        more_red=(
            ("karakeep", _route("rate-limit", "csp-karakeep-assets")),
            (
                "karakeep",
                _csp("script-src 'self'; connect-src 'none'; form-action 'none'"),
            ),
            (
                "karakeep",
                _csp(
                    "sandbox; script-src 'none'; connect-src 'none'; form-action 'none'"
                ),
            ),
        ),
        more_green=(
            (
                "karakeep",
                _csp("script-src 'none'; connect-src 'none'; form-action 'none'"),
            ),
        ),
        must_find=frozenset({"karakeep-assets", "csp-karakeep-assets"}),
    ),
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
        # 104 traefik.io objects render: 78 IngressRoutes, 22 Middlewares, 4 TLSOptions.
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
        name="pi5-secret-seed-volumes-are-memory",
        reason=(
            "A Secret mount is memory. On daniel-pi5, whose disk is an SD card, a container "
            "that mounts one writes only `medium: Memory` emptyDirs."
        ),
        select=_pods_admitted_to_the_pi5,
        offence=_disk_backed_seed_offence,
        red=("homepage", _seeding_pod({})),
        green=("homepage", _seeding_pod({"medium": "Memory", "sizeLimit": "64Mi"})),
        must_find=frozenset({"homepage"}),
    ),
    Property(
        name="hostvars-addresses-are-the-hosts-own",
        reason=(
            "loki-homelab's push-route grant and each host-backed EndpointSlice "
            "(scripts/renderer/builders/edge.py:host_service) take a host's address from "
            "server_ip through hostvars. A hostvars without the host's entry renders `None` "
            "with every validator green, so the row compares each with the host's own literal."
        ),
        select=_hostvars_addresses,
        offence=_hostvars_address_offence,
        red=("loki-homelab", _admitting("None")),
        green=("loki-homelab", _admitting(_host_ip("daniel-pi0"))),
        more_red=(("deploy-ui", _host_slice("None")),),
        more_green=(("deploy-ui", _host_slice(_host_ip("daniel-box"))),),
        must_find=frozenset(_ADMITTED_HOST) | {"deploy-ui-host", "tft-dev-host"},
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
    Property(
        name="the-bouncer-runs-no-usage-metrics-ticker",
        reason=(
            "The plugin's default is 600, so an unset key starts the ticker too. The "
            "`DECIDED: no usage-metrics ticker` comment in traefik's "
            "builder_lib/middlewares.py has the ruling."
        ),
        select=_bouncer_plugins,
        offence=_metrics_ticker_offence,
        red=("traefik", {"crowdsecMode": "stream"}),
        green=("traefik", {"metricsUpdateIntervalSeconds": 0}),
        more_red=(("traefik", {"metricsUpdateIntervalSeconds": 600}),),
        must_find=frozenset({"crowdsec"}),
    ),
    Property(
        name="a-crowdsec-outage-pages-before-the-edge-closes",
        reason=(
            "The bouncer answers 403 on every route after updateMaxFailure missed polls, one a "
            "minute. The `DECIDED:` comment in traefik's builder_lib/middlewares.py has the ruling."
        ),
        select=_bouncer_plugins,
        offence=_outage_wait_offence,
        red=("traefik", {"updateMaxFailure": 5}),
        green=("traefik", {"updateMaxFailure": 59}),
        more_red=(
            ("traefik", {"crowdsecMode": "stream"}),
            ("traefik", {"updateMaxFailure": -1}),
        ),
        must_find=frozenset({"crowdsec"}),
    ),
)
