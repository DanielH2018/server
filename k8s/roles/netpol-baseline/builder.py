"""netpol-baseline's manifests: the namespace baselines and the per-workload fences.

`manifests` writes the homelab policies, and `deferred` the four observability ones.
"""

import json
from collections.abc import Sequence

from lib.guard_jinja_env import ansible_bool
from renderer.builders import edge
from renderer.builders.payload import role_scripts
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest8 import digest8
from renderer.renderer_lib.digest_job import (
    NOBODY,
    SERVICE_ACCOUNT_CA,
    VERIFY_KIND,
    named_job,
    script_configmap,
    script_container,
)
from renderer.template_filters.homepage_tiles import netpol_caller_fences
from renderer.template_filters.scrape_jobs import metrics_port

from .builder_lib.verify import exempt_sets, probe_rows, verify_rbac

OBSERVABILITY = "observability"


def enabled(ctx: Context, lever: str) -> bool:
    """Whether the role default `lever` reads true, coerced as a template's `| bool` does.

    A string 'false' is truthy in Python, so the lever goes through `ansible_bool`.
    """
    return ansible_bool(ctx[lever])


def allow_all() -> list[Manifest]:
    """The ingress of a policy whose lever is off: one empty rule admits everything.

    `ingress: []` would be the exact opposite and deny everything, which is the easiest
    thing in these policies to get backwards.
    """
    return [{}]


def policy(
    name: str,
    namespace: str,
    selector: Manifest,
    rules: Sequence[Manifest],
    *,
    enforced: bool,
) -> Manifest:
    """An ingress-only NetworkPolicy that admits `rules`, or everything when not `enforced`.

    INGRESS ONLY: an egress rule would be enforced and cut DNS unless it admits CoreDNS.
    The allow-all body is the rollback lever: Flux deletes a policy dropped from the render.
    """
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": name, "namespace": namespace},
        "spec": {
            "podSelector": selector,
            "policyTypes": ["Ingress"],
            "ingress": list(rules) if enforced else allow_all(),
        },
    }


def rule(
    peers: Sequence[Manifest] | None = None, ports: Sequence[Manifest] | None = None
) -> Manifest:
    """One ingress rule. A rule with no `peers` admits every source on its `ports`.

    `peers=None` omits `from`, which admits every source by statement. `peers=[]` raises:
    Kubernetes reads `from: []` as allow-all too, so an empty list would open the rule by
    accident.
    """
    admitted: Manifest = {}
    if peers is not None:
        if not peers:
            raise ValueError(
                "an ingress rule got an empty peer list, which admits every source"
            )
        admitted["from"] = list(peers)
    if ports is not None:
        admitted["ports"] = list(ports)
    return admitted


def port(number: int, protocol: str = "TCP") -> Manifest:
    return {"port": number, "protocol": protocol}


def app_selector(*names: str) -> Manifest:
    """The pods labelled `app: <name>`, or any of several names."""
    if len(names) == 1:
        return {"matchLabels": {"app": names[0]}}
    return {
        "matchExpressions": [
            {"key": "app", "operator": "In", "values": list(names)},
        ]
    }


def app(name: str) -> Manifest:
    """A peer: the pods labelled `app: <name>` in the policy's own namespace."""
    return {"podSelector": app_selector(name)}


def namespaced(namespace: str, selector: Manifest) -> Manifest:
    """A peer in another namespace.

    namespaceSelector and podSelector are siblings in ONE item, so they AND; as two items
    they would OR.
    """
    return {
        "namespaceSelector": {
            "matchLabels": {"kubernetes.io/metadata.name": namespace}
        },
        "podSelector": selector,
    }


def cidrs(addresses: Sequence[str]) -> list[Manifest]:
    return [{"ipBlock": {"cidr": address}} for address in addresses]


def fence_cidrs(
    ctx: Context, variable: str, first: int | None = None
) -> list[Manifest]:
    """The ipBlock peers of a fence whose only peers are the list `variable` names.

    An empty list fails the render naming `variable`, because the rule would otherwise admit
    every source on its port. `first` keeps the leading entries only.
    """
    addresses = list(ctx[variable])[:first]
    if not addresses:
        raise ValueError(
            f"{variable} is empty, so the fence it feeds would admit every source; "
            "set it to the addresses that may connect"
        )
    return cidrs(addresses)


def baseline_selector(scope: str) -> Manifest:
    """The pods a namespace baseline selects.

    `namespace` selects every pod EXCEPT the opt-outs: a bare `{}` would ADD this
    allow-list to tighter policies. DoesNotExist, not `NotIn: ["true"]`, which reads two
    ways for an absent key. Any other scope selects the pods that opt in.
    """
    if scope == "namespace":
        return {
            "matchExpressions": [
                {"key": "netpol-baseline-exempt", "operator": "DoesNotExist"}
            ]
        }
    return {"matchLabels": {"netpol-baseline": "enforced"}}


HOMELAB_LEVER = "netpol_baseline_enforced"


def homelab_fence(
    ctx: Context, name: str, rules: list[Manifest], app_label: str = ""
) -> Manifest:
    """A policy in `k8s_namespace` selecting `app: <app_label or name>`, behind the homelab lever."""
    return policy(
        name,
        ctx["k8s_namespace"],
        app_selector(app_label or name),
        rules,
        enforced=enabled(ctx, HOMELAB_LEVER),
    )


def homelab_baseline(ctx: Context) -> Manifest:
    """Kubernetes admits every connection by default; this baseline makes the other policies mean something."""
    return policy(
        "baseline-ingress",
        ctx["k8s_namespace"],
        baseline_selector(ctx["netpol_baseline_scope"]),
        [
            rule(
                [
                    # Traefik is the front door for every web UI. Bare podSelector = this
                    # namespace only.
                    app("traefik"),
                    namespaced(OBSERVABILITY, app_selector("prometheus")),
                    *cidrs(ctx["netpol_baseline_node_cidrs"]),
                ]
            )
        ],
        enforced=enabled(ctx, HOMELAB_LEVER),
    )


def callers(ctx: Context) -> list[Manifest]:
    """One additive caller fence per services entry carrying `netpol_from`.

    That covers authelia, speedtest, ical-proxy, home-assistant, karakeep, scrutiny and
    livesync. Each admits its listed callers on the entry's `port`, and the reason for each
    caller sits beside it in k8s/services.yml. `edge.networkpolicy` says which fences fit
    this shape.
    `netpol_callers` adds homepage to that list for an entry setting `homepage_widget: true`
    (ical-proxy, scrutiny), and an entry carrying only that key still gets a fence.

    The fence selects, and is named after, the entry's `netpol_app` where the entry sets one
    and the entry's own name otherwise. scrutiny sets it because its pod label is
    `scrutiny-web`, not `scrutiny`.

    An entry also lists `netpol_fences: [{app, port, from}]` for a sub-workload of its role
    that has no entry of its own (freshrss's feed cache). Each item carries its own pod
    label and port, because the entry's `port` describes the entry's workload, not the
    sub-workload. An item whose role renders it sets `role_owned: true`, and
    `netpol_caller_fences` skips it (authelia's session store, karakeep's backends).

    With `netpol_baseline_enforced` off, each fence admits everything.
    """
    # DECIDED: an entry with `netpol_role_owned: true` is skipped here, because its own role
    # renders the policy.
    fences = []
    for entry in netpol_caller_fences(ctx["services"]):
        caller_fence = edge.networkpolicy(
            ctx, entry["app"], entry["port"], entry["callers"]
        )
        if not enabled(ctx, HOMELAB_LEVER):
            caller_fence["spec"]["ingress"] = [{}]
        fences.append(caller_fence)
    return fences


def crowdsec_sidecars(ctx: Context) -> list[Manifest]:
    """One additive policy per `crowdsec_k8s_sidecar_agents` entry; the sidecar carries its host pod's labels.

    Only prometheus may reach :6060: agent metrics enumerate every parser and scenario.
    Safe only for a pod another ingress policy already selects; otherwise this would isolate
    it to :6060.
    """
    # DECIDED: the CrowdSec agent sidecars' :6060 grant admits prometheus from the
    # observability namespace, so it stays off the callers model.
    return [
        homelab_fence(
            ctx,
            f"{agent}-crowdsec-agent-metrics",
            [
                rule(
                    [namespaced(OBSERVABILITY, app_selector("prometheus"))],
                    [port(6060)],
                )
            ],
            app_label=agent,
        )
        for agent in ctx["crowdsec_k8s_sidecar_agents"]
    ]


def crowdsec(ctx: Context) -> Manifest:
    # DECIDED: crowdsec admits traefik on two ports (LAPI and AppSec) and prometheus from
    # another namespace, so this fence stays bespoke.
    return homelab_fence(
        ctx,
        "crowdsec",
        [
            # LAPI (8080) and AppSec (7422): the Traefik bouncer plugin.
            rule([app("traefik")], [port(8080), port(7422)]),
            # Own `from` item: sibling peers share the rule's ports list, which would hand
            # these callers AppSec.
            rule(
                [
                    app("authelia"),
                    app("crowdsec-verify"),
                    app("traefik-precheck"),
                ],
                [port(8080)],
            ),
            rule(
                [namespaced(OBSERVABILITY, app_selector("prometheus"))],
                [
                    port(metrics_port(ctx["services"], "crowdsec")),
                    # The sidecar shares the pod's network identity, so its port needs its
                    # own entry.
                    port(metrics_port(ctx["services"], "crowdsec-jobs")),
                ],
            ),
        ],
    )


def jellyfin(ctx: Context) -> Manifest:
    # DECIDED: jellyfin's :8096 is open to every source for its LAN clients, so this fence
    # stays bespoke.
    return homelab_fence(
        ctx,
        "jellyfin",
        [
            # :8096 stays open: LAN clients reach the jellyfin-lan VIP directly and arrive
            # as their own addresses.
            rule(ports=[port(8096)])
        ],
    )


def loki_homelab(ctx: Context) -> Manifest:
    """The homelab loki's callers, not the observability `loki` (`loki_callers`); both listen on 3100."""
    # DECIDED: loki-homelab admits grafana from the observability namespace, so this fence
    # stays bespoke, and whole: a split would give one pod's fence two owners.
    return homelab_fence(
        ctx,
        "loki-homelab",
        [
            rule(
                [
                    app("alloy"),
                    app("homelab-mcp"),
                    app("monitor-bridge"),
                    app("valheim-stats"),
                    namespaced(
                        ctx["k8s_observability_namespace"], app_selector("grafana")
                    ),
                ],
                [port(3100)],
            )
        ],
    )


def mosquitto(ctx: Context) -> Manifest:
    # DECIDED: mosquitto admits the host-side kubelet probes through
    # netpol_baseline_node_cidrs ipBlocks, so this fence stays bespoke.
    return homelab_fence(
        ctx,
        "mosquitto",
        [
            rule(
                [
                    app("zigbee2mqtt"),
                    app("home-assistant"),
                    *cidrs(ctx["netpol_baseline_node_cidrs"]),
                ],
                [port(1883)],
            ),
            # blackbox-exporter's tcp_connect to the mosquitto-lan VIP arrives as its real
            # pod IP (ETP=Local).
            rule([app("blackbox-exporter")], [port(1883)]),
        ],
    )


def netpol_sentinel(ctx: Context) -> Manifest:
    """A positive control: a FENCED pod that admits the probe proves the admit path works, which an unfenced pod cannot.

    speedtest, not littlelink (the verify Job's DENIED target). A new probe's pod gets
    `netpol-probe: control` and dials `speedtest:80`.
    """
    # DECIDED: the sentinel admits pods by the `netpol-probe: control` label, not by an
    # `app:` label, and its name differs from the app it selects, so it stays bespoke.
    return homelab_fence(
        ctx,
        "netpol-sentinel",
        [
            # Adds the probe pods only; speedtest's real callers come from the baseline.
            rule(
                [{"podSelector": {"matchLabels": {"netpol-probe": "control"}}}],
                [port(80)],
            )
        ],
        app_label="speedtest",
    )


def nut(ctx: Context) -> Manifest:
    # DECIDED: nut admits daniel-server's host-side shutdown chain through node-CIDR and
    # flannel.1 ipBlocks, so this fence stays bespoke.
    return homelab_fence(
        ctx,
        "nut",
        [
            rule(
                [
                    app("peanut"),
                    app("home-assistant"),
                    app("blackbox-exporter"),
                    app("nut-exporter"),
                    *cidrs(ctx["netpol_baseline_node_cidrs"]),
                    *cidrs(ctx["k3s_flannel_node_ips"]),
                ],
                [port(3493)],
            )
        ],
    )


def pihole(ctx: Context) -> Manifest:
    # DECIDED: pihole's :53 is open to every source over UDP and TCP, so this fence stays
    # bespoke, and whole: a split would give one pod's fence two owners.
    return homelab_fence(
        ctx,
        "pihole",
        [
            rule(ports=[port(53, "UDP"), port(53)]),
            # The admin UI and API.
            rule(
                [
                    app("airflow-task"),
                    app("traefik"),
                    app("pihole-exporter"),
                    app("pihole-gravity"),
                ],
                [port(80)],
            ),
        ],
    )


def tft_assistant(ctx: Context) -> Manifest:
    # DECIDED: tft-assistant admits daniel-box's host through its flannel.1 ipBlock, so this
    # fence stays bespoke. `tft dev` there reads the live page through the Service, and any
    # process on that host can also PUT the notes, a cost the operator accepted.
    return homelab_fence(
        ctx,
        "tft-assistant-dev-host",
        [
            # daniel-box's flannel.1 address: k8s/vars.yml lists daniel-box first.
            rule(fence_cidrs(ctx, "k3s_flannel_node_ips", 1), [port(8080)])
        ],
        app_label="tft-assistant",
    )


def traefik(ctx: Context) -> Manifest:
    # DECIDED: traefik's fence is an ipBlock origin lock on :8443, a from-less :8000 and a
    # cross-namespace prometheus grant on :8080, so it stays bespoke.
    return homelab_fence(
        ctx,
        "traefik",
        [
            # The http->https redirect entrypoint. These are pod ports, not Service ports,
            # because a NetworkPolicy matches after DNAT.
            rule(ports=[port(8000)]),
            # The origin lock: a client that knows the origin's address cannot skip
            # Cloudflare's WAF.
            rule(
                fence_cidrs(ctx, "netpol_baseline_traefik_https_sources"),
                [port(8443)],
            ),
            rule(
                [namespaced(OBSERVABILITY, app_selector("prometheus"))],
                [port(8080)],
            ),
        ],
    )


def valheim(ctx: Context) -> Manifest:
    """The game port is open to every source: players are not enumerable.

    UDP needs BOTH ports: 2457 is the server-browser query port.
    """
    # DECIDED: valheim opens two UDP ports to every source, so this fence stays bespoke.
    return homelab_fence(
        ctx, "valheim", [rule(ports=[port(2456, "UDP"), port(2457, "UDP")])]
    )


def wg_easy(ctx: Context) -> Manifest:
    """51820/UDP stays OPEN: clients dial from the internet and WireGuard authenticates by key, so an ipBlock is meaningless.

    51821/TCP: no rule; the baseline admits traefik and prometheus.
    """
    # DECIDED: wg-easy's 51820/UDP listener is open to the internet, so this fence stays
    # bespoke.
    return homelab_fence(ctx, "wg-easy", [rule(ports=[port(51820, "UDP")])])


OBSERVABILITY_LEVER = "netpol_baseline_obs_enforced"


def observability_fence(
    ctx: Context, name: str, app_label: str, rules: list[Manifest]
) -> Manifest:
    """A policy in the observability namespace selecting `app: <app_label>`, behind its own lever."""
    return policy(
        name,
        ctx["k8s_observability_namespace"],
        app_selector(app_label),
        rules,
        enforced=enabled(ctx, OBSERVABILITY_LEVER),
    )


def observability_baseline(ctx: Context) -> Manifest:
    """A NetworkPolicy selects pods only in its own namespace, so observability needs its own baseline."""
    # DECIDED: the observability baseline selects a whole other namespace and admits traefik
    # across namespaces plus node ipBlocks, so it stays bespoke.
    return policy(
        "netpol-baseline-observability",
        ctx["k8s_observability_namespace"],
        baseline_selector(ctx["netpol_baseline_obs_scope"]),
        [
            rule(
                [
                    # Traefik lives in the homelab namespace, so it needs a
                    # namespaceSelector.
                    namespaced(ctx["k8s_namespace"], app_selector("traefik")),
                    # The whole namespace, which is sound while observability is the only
                    # role that renders into it.
                    {"podSelector": {}},
                    *cidrs(ctx["netpol_baseline_obs_node_cidrs"]),
                ]
            )
        ],
        enforced=enabled(ctx, OBSERVABILITY_LEVER),
    )


def alertmanager_callers(ctx: Context) -> Manifest:
    """Who reaches Alertmanager from the homelab namespace.

    Other callers come from the observability baseline.
    """
    # DECIDED: alertmanager-callers sits in the observability namespace and admits
    # loki-homelab and karma from the homelab namespace, so it stays bespoke.
    return observability_fence(
        ctx,
        "alertmanager-callers",
        "alertmanager",
        [
            rule(
                [
                    namespaced(
                        ctx["k8s_namespace"], app_selector("loki-homelab", "karma")
                    )
                ],
                [port(9093)],
            )
        ],
    )


def loki_callers(ctx: Context) -> Manifest:
    """Who reaches the observability loki, not `loki-homelab`, from the homelab namespace.

    Host processes come from the observability baseline.
    """
    # DECIDED: loki-callers sits in the observability namespace and admits homelab-mcp and
    # airflow-task from the homelab namespace, so it stays bespoke.
    return observability_fence(
        ctx,
        "loki-callers",
        "loki",
        [
            rule(
                [
                    namespaced(
                        ctx["k8s_namespace"],
                        app_selector("airflow-task", "homelab-mcp"),
                    )
                ],
                [port(3100)],
            )
        ],
    )


def prometheus_callers(ctx: Context) -> Manifest:
    """Who reaches Prometheus from the homelab namespace, plus flux-system's soak Job.

    Host processes and the API server's proxy come from the observability baseline.
    """
    # DECIDED: prometheus-callers sits in the observability namespace and admits callers
    # from the homelab namespace and from flux-system, so it stays bespoke.
    return observability_fence(
        ctx,
        "prometheus-callers",
        "prometheus",
        [
            rule(
                [
                    namespaced(
                        ctx["k8s_namespace"],
                        app_selector(
                            "monitor-bridge",
                            "homelab-mcp",
                            "homepage",
                            "crowdsec-verify",
                            "airflow-task",
                            "karma",
                        ),
                    ),
                    namespaced("flux-system", app_selector("soak")),
                ],
                [port(9090)],
            )
        ],
    )


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "networkpolicy-callers.yaml": callers(ctx),
        "networkpolicy-crowdsec-sidecars.yaml": crowdsec_sidecars(ctx),
        "networkpolicy-crowdsec.yaml": [crowdsec(ctx)],
        "networkpolicy-jellyfin.yaml": [jellyfin(ctx)],
        "networkpolicy-loki-homelab.yaml": [loki_homelab(ctx)],
        "networkpolicy-mosquitto.yaml": [mosquitto(ctx)],
        "networkpolicy-netpol-sentinel.yaml": [netpol_sentinel(ctx)],
        "networkpolicy-nut.yaml": [nut(ctx)],
        "networkpolicy-pihole.yaml": [pihole(ctx)],
        "networkpolicy-tft-assistant.yaml": [tft_assistant(ctx)],
        "networkpolicy-traefik.yaml": [traefik(ctx)],
        "networkpolicy-valheim.yaml": [valheim(ctx)],
        "networkpolicy-wg-easy.yaml": [wg_easy(ctx)],
        "networkpolicy.yaml": [homelab_baseline(ctx)],
    }


def deferred(ctx: Context) -> dict[str, list[Manifest]]:
    """The observability namespace's policies, applied after every other tag's Kustomization."""
    return {
        "networkpolicy-alertmanager.yaml": [alertmanager_callers(ctx)],
        "networkpolicy-loki.yaml": [loki_callers(ctx)],
        "networkpolicy-observability.yaml": [observability_baseline(ctx)],
        "networkpolicy-prometheus.yaml": [prometheus_callers(ctx)],
    }


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """`netpol-baseline-verify`: the Job that proves the policies fence what they claim to.

    `netpol-baseline-verify` depends on `netpol-baseline-deferred`, so the Job starts once the
    deferred observability policies have applied.

    The pod must be on no caller list, because every `refused` row must refuse it.

    DECIDED: the spec carries a digest of every policy this builder writes, the deferred
    observability four included, so a policy change reruns the Job. A fence another role
    renders does not rerun it.

    DECIDED: the readiness gate is an initContainer, not a step of the main container's
    script: its `SSL_CERT_FILE` replaces the image's CA bundle, which the liveness leg needs.
    """
    name = "netpol-baseline-verify"
    namespace = ctx["k8s_namespace"]
    script = "netpol_baseline_verify.py"
    docs = ctx["manifests_documents"]
    configmap = script_configmap(
        namespace,
        name,
        role_scripts(ctx, f"files/{script}"),
    )
    order = sorted(docs, key=lambda file: (file != "networkpolicy.yaml", file))
    render_digest8 = digest8([doc for file in order for doc in docs[file]])
    homelab = enabled(ctx, "netpol_baseline_enforced")
    gate_rows, leg_rows = probe_rows(ctx)
    gate_env = [
        {"name": "NETPOL_VERIFY_STAGE", "value": "gate"},
        {"name": "GATE_TARGETS", "value": json.dumps(gate_rows)},
        {"name": "EXEMPT_SETS", "value": json.dumps(exempt_sets(ctx))},
        {"name": "SSL_CERT_FILE", "value": SERVICE_ACCOUNT_CA},
        {"name": "NETPOL_VERIFY_DIGEST8", "value": render_digest8},
    ]
    legs_env = [
        {"name": "NETPOL_VERIFY_STAGE", "value": "legs"},
        {
            "name": "CONTROL_URL",
            "value": f"http://traefik.{namespace}.svc.cluster.local:80/",
        },
        {
            "name": "SENTINEL_URL",
            "value": f"http://speedtest.{namespace}.svc.cluster.local:80/",
        },
        # The liveness and DNS legs test the homelab baseline, so they run only under its
        # lever.
        {
            "name": "LIVENESS_URL",
            "value": f"https://www.local.{ctx['domain']}/" if homelab else "",
        },
        {"name": "TARGETS", "value": json.dumps(leg_rows)},
        # daniel-pi.lan is pihole-only, so it traverses `forward .`; the trailing dot skips the
        # search list against `ndots:5`.
        {
            "name": "DNS_NAMES",
            "value": "daniel-pi.lan.,daniel-pi.lan" if homelab else "",
        },
        {"name": "NETPOL_VERIFY_DIGEST8", "value": render_digest8},
    ]
    spec = {
        # A flaky probe fails rather than passing on a retry.
        "backoffLimit": 0,
        # Above the worst case under DROP rather than REJECT (~310s), below the 600s
        # `k8s_roles.ROLLOUT_TIMEOUT_DEFAULT`.
        "activeDeadlineSeconds": 480,
        "template": {
            "metadata": {
                "labels": {
                    "app": name,
                    # Admits this pod to the sentinel (speedtest:80) and nothing else.
                    "netpol-probe": "control",
                }
            },
            "spec": {
                "serviceAccountName": name,
                # The gate reads EndpointSlices with this token. The legs never read it.
                "automountServiceAccountToken": True,
                "restartPolicy": "Never",
                "enableServiceLinks": False,
                "securityContext": NOBODY,
                "initContainers": [
                    script_container(ctx, "gate", "/verify", script, gate_env)
                ],
                "containers": [
                    script_container(ctx, "verify", "/verify", script, legs_env)
                ],
                "volumes": [
                    {
                        "name": "script",
                        "configMap": {"name": configmap["metadata"]["name"]},
                    }
                ],
            },
        },
    }
    return {
        "job.yaml": [configmap, named_job(namespace, name, spec, VERIFY_KIND)],
        "rbac.yaml": verify_rbac(ctx),
    }
