"""Rendered-manifest property rows about the callers a NetworkPolicy must keep admitting.

`test_rendered_properties.py` runs these rows beside its own. The rules for what makes a row are in
its docstring.
"""

from _manifest_guards import ALL_VARS_VALUES
from _k8s_render import pod_spec
from _property_table import Property

_CNI0 = ALL_VARS_VALUES["k3s_cni0_gateways"]
_FLANNEL = ALL_VARS_VALUES["k3s_flannel_node_ips"]
_BOX_FLANNEL = _FLANNEL[0]

_MQTT = (
    "an MQTT client arrives as its own pod IP, so only its podSelector admits it, and Zigbee "
    "and Home Assistant stop together without the broker"
)
_OTELQ = (
    "otelq dials Loki, Prometheus and Tempo through a loopback hostPort on whichever node runs "
    "the pod, so its connection arrives from that node's cni0"
)

# policy -> the port its callers dial -> caller -> what breaks without it. A caller is an `app:`
# label or a node address, and None stands for a rule that names no port.
_NEEDED: dict[str, tuple[int | None, dict[str, str]]] = {
    "crowdsec": (
        8080,
        {
            "authelia": "authelia's crowdsec-agent sidecar carries its pod's label. Refused, it "
            "crash-loops, authelia goes unready and every single sign-on route goes down",
            "traefik-precheck": "the precheck Job holds `traefik` until it reaches the LAPI",
        },
    ),
    "mosquitto": (1883, {"zigbee2mqtt": _MQTT, "home-assistant": _MQTT}),
    "nut": (
        3493,
        dict.fromkeys(
            _FLANNEL,
            "a host process on the other node arrives as its node's flannel.1 address",
        ),
    ),
    "netpol-baseline-observability": (
        None,
        dict.fromkeys(_CNI0, _OTELQ)
        | {
            _BOX_FLANNEL: "the API server on daniel-box proxies Headlamp's Prometheus plugin, "
            "and arrives as this address when Prometheus runs on daniel-server"
        },
    ),
}


def _fences(role: str, tpl: str, doc: dict):
    if doc.get("kind") == "NetworkPolicy" and doc["metadata"]["name"] in _NEEDED:
        yield doc["metadata"]["name"], doc


def _caller(peer: dict) -> str | None:
    if "namespaceSelector" in peer:
        return None
    if "ipBlock" in peer:
        return peer["ipBlock"]["cidr"]
    return peer["podSelector"].get("matchLabels", {}).get("app")


def _missing_callers(role: str, doc: dict) -> str | None:
    port, needed = _NEEDED[doc["metadata"]["name"]]
    admitted = {
        _caller(peer)
        for rule in doc["spec"]["ingress"]
        if port is None or port in [p["port"] for p in rule.get("ports", [])]
        for peer in rule.get("from", [])
    }
    lost = [f"{name}: {why}" for name, why in needed.items() if name not in admitted]
    return "; ".join(lost) or None


def _fence(name: str, port: int, *apps: str) -> dict:
    peers = [{"podSelector": {"matchLabels": {"app": app}}} for app in apps]
    return {
        "metadata": {"name": name},
        "spec": {"ingress": [{"from": peers, "ports": [{"port": port}]}]},
    }


# Each flag turns the query port into a write or control API for every caller the fence admits.
_WRITE_FLAGS = (
    "--web.enable-admin-api",
    "--web.enable-lifecycle",
    "--web.enable-remote-write-receiver",
    "--web.enable-otlp-receiver",
)


def _prometheus_server(role: str, tpl: str, doc: dict):
    if doc.get("kind") == "Deployment" and doc["metadata"]["name"] == "prometheus":
        for container in pod_spec(doc)["containers"]:
            if container["name"] == "prometheus":
                yield "prometheus", container


def _write_api_offence(role: str, container: dict) -> str | None:
    found = [a for a in container["args"] if a.split("=")[0] in _WRITE_FLAGS]
    return f"runs with {', '.join(found)}" if found else None


FENCE_PROPERTIES = (
    Property(
        name="a-fence-keeps-the-callers-that-break-without-it",
        reason=(
            "Each caller below has a failure that does not point at the fence, so a peer that "
            "looks redundant gets deleted and something else goes down. Put the peer back, or "
            "drop its line from `_NEEDED` in the change that removes the caller."
        ),
        select=_fences,
        offence=_missing_callers,
        red=("netpol-baseline", _fence("crowdsec", 8080, "traefik-precheck")),
        green=(
            "netpol-baseline",
            _fence("crowdsec", 8080, "authelia", "traefik-precheck"),
        ),
        more_red=(
            (
                "netpol-baseline",
                _fence("crowdsec", 7422, "authelia", "traefik-precheck"),
            ),
        ),
        min_matches=len(_NEEDED),
        must_find=frozenset(_NEEDED),
    ),
    Property(
        name="prometheus-serves-no-write-api",
        reason=(
            "A NetworkPolicy filters by port, not by path, so every caller `prometheus-callers` "
            "admits reaches everything port 9090 serves. That is a read grant only while "
            "Prometheus runs without its admin, lifecycle and receiver flags."
        ),
        select=_prometheus_server,
        offence=_write_api_offence,
        red=("observability", {"args": ["--web.enable-admin-api"]}),
        green=("observability", {"args": ["--config.auto-reload"]}),
        more_red=(("observability", {"args": ["--web.enable-lifecycle=true"]}),),
        must_find=frozenset({"prometheus"}),
    ),
)
