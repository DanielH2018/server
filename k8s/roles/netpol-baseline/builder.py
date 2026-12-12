"""netpol-baseline's manifests: the namespace baselines and the per-workload fences.

The homelab policies are the top-level files. The four observability policies are the files
`manifests_deferred_files` lists, which the armed apply's `-n homelab` would refuse.
"""

import json
from collections.abc import Sequence

from lib.guard_jinja_env import ansible_bool
from renderer.builders import edge
from renderer.builders.payload import role_file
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
from renderer.template_filters.scrape_jobs import entry_port, metrics_port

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
    The allow-all body is the rollback lever, since apply does not prune and `kubectl
    delete` is denied.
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

    Each fence reads `netpol_baseline_enforced`, so the rollback lever still covers it; the
    reasoning is in `traefik`.
    """
    # DECIDED: an entry with `netpol_role_owned: true` is skipped here, because its own role
    # renders the same NetworkPolicy so that `--tags <svc>` carries the fence (sonarr, radarr,
    # prowlarr, qbittorrent, bazarr, headlamp). Rendering it here too would apply two objects
    # of one name from two roles, the last apply winning. netpol-baseline's CLAUDE.md, "Where
    # a per-workload policy lives", has the rule.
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
    # The callers model (`netpol_from` / `netpol_fences`, shape in
    # scripts/renderer/builders/edge.py:networkpolicy) renders one TCP port admitting same-namespace
    # `app:` peers, and its header rules out growing it to absorb another shape.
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
    # The callers model (`netpol_from` / `netpol_fences`, shape in
    # scripts/renderer/builders/edge.py:networkpolicy) renders one TCP port admitting same-namespace
    # `app:` peers, and its header rules out growing it to absorb another shape.
    return homelab_fence(
        ctx,
        "crowdsec",
        [
            # LAPI (8080) and AppSec (7422): the Traefik bouncer plugin.
            rule([app("traefik")], [port(8080), port(7422)]),
            # Own `from` item: sibling peers share the rule's ports list, which would hand
            # node agents AppSec.
            rule(
                [
                    app("crowdsec-node-agent"),
                    # A crowdsec-agent SIDECAR inherits its pod's labels, so authelia's
                    # traffic arrives as `app: authelia`.
                    # Omitting it crash-loops the sidecar, unreadies authelia and breaks SSO.
                    app("authelia"),
                    # crowdsec-verify never dials AppSec, so it sits outside traefik's rule.
                    app("crowdsec-verify"),
                    # traefik-precheck never dials AppSec. It must be live before the Job is
                    # switched on (`traefik_k8s_bouncer_key_precheck`): a refused precheck
                    # holds `traefik`.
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
    # The callers model (`netpol_from` / `netpol_fences`, shape in
    # scripts/renderer/builders/edge.py:networkpolicy) renders one TCP port admitting same-namespace
    # `app:` peers, and its header rules out growing it to absorb another shape.
    # Do not reach for `from_apps: []`: it renders `from:` as null, which admits every
    # source by accident rather than by statement.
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
    """The homelab loki's callers, not the observability `loki` (`loki_callers`); both listen on 3100.

    Callers beyond the baseline: airflow-task, alloy (both nodes), homelab-mcp,
    monitor-bridge, valheim-stats, and grafana from the observability namespace.
    """
    # DECIDED: loki-homelab admits grafana from the observability namespace, so this fence
    # stays bespoke.
    # The callers model (`netpol_from` / `netpol_fences`, shape in
    # scripts/renderer/builders/edge.py:networkpolicy) renders one TCP port admitting same-namespace
    # `app:` peers, and its header rules out growing it to absorb another shape.
    # One rule here would fit that model on its own, but splitting it out leaves this file
    # behind anyway, doubles the policy objects on one pod and renames a live object under
    # the armed prune, so the whole fence keeps one owner.
    return homelab_fence(
        ctx,
        "loki-homelab",
        [
            rule(
                [
                    app("airflow-task"),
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
    # The callers model (`netpol_from` / `netpol_fences`, shape in
    # scripts/renderer/builders/edge.py:networkpolicy) renders one TCP port admitting same-namespace
    # `app:` peers, and its header rules out growing it to absorb another shape.
    return homelab_fence(
        ctx,
        "mosquitto",
        [
            # DO NOT DELETE the zigbee2mqtt and home-assistant podSelectors: they alone
            # admit the MQTT clients, and no ipBlock substitutes (pod -> ClusterIP -> pod
            # preserves the pod IP).
            # The cni0 ipBlocks admit kubelet probes and duplicate the baseline only once
            # the pod carries `netpol-baseline: enforced`; keep them until that label lands.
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
    # The callers model (`netpol_from` / `netpol_fences`, shape in
    # scripts/renderer/builders/edge.py:networkpolicy) renders one TCP port admitting same-namespace
    # `app:` peers, and its header rules out growing it to absorb another shape.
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
    # The callers model (`netpol_from` / `netpol_fences`, shape in
    # scripts/renderer/builders/edge.py:networkpolicy) renders one TCP port admitting same-namespace
    # `app:` peers, and its header rules out growing it to absorb another shape.
    return homelab_fence(
        ctx,
        "nut",
        [
            # No ipBlock substitutes for the pod callers (pod -> ClusterIP -> pod preserves
            # the pod IP); the node entries cover host processes.
            # The cni0 entries duplicate the baseline only once nut carries
            # `netpol-baseline: enforced`; keep them until then.
            # The flannel.1 entries are load-bearing: a cross-node host packet arrives as
            # the SENDING node's flannel.1 address.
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
    # bespoke.
    # The callers model (`netpol_from` / `netpol_fences`, shape in
    # scripts/renderer/builders/edge.py:networkpolicy) renders one TCP port admitting same-namespace
    # `app:` peers, and its header rules out growing it to absorb another shape.
    # One rule here would fit that model on its own, but splitting it out leaves this file
    # behind anyway, doubles the policy objects on one pod and renames a live object under
    # the armed prune, so the whole fence keeps one owner.
    return homelab_fence(
        ctx,
        "pihole",
        [
            # :53 stays open: it serves every LAN client and cluster DNS (CoreDNS forwards
            # from a kube-system pod).
            rule(ports=[port(53, "UDP"), port(53)]),
            # The admin UI and API, fenced to the callers below.
            #
            # pihole-exporter polls the v6 admin API on this same port — Pi-hole serves no
            # separate metrics endpoint — and it polls BOTH instances, which is why this
            # policy's `app: pihole` selector matters here rather than the Service's
            # two-label one.
            #
            # pihole-gravity is pihole's gravity reconcile Job, which writes the declared
            # blocklists through the same API on both instances
            # (pihole/templates/verify-inert/gravity.yaml.j2).
            #
            # airflow-task is the warehouse's dns_daily_rollup, which reads both instances'
            # query databases through the same API
            # (airflow/files/dags/homelab_warehouse/dns_history.py).
            rule(
                [
                    app("airflow-task"),
                    app("traefik"),
                    app("homepage"),
                    app("pihole-exporter"),
                    app("pihole-gravity"),
                ],
                [port(80)],
            ),
        ],
    )


def tft_assistant(ctx: Context) -> Manifest:
    # DECIDED: tft-assistant admits daniel-box's host through its flannel.1 ipBlock, so this
    # fence stays bespoke.
    # The operator ruled on 2026-12-03 that `tft dev` on daniel-box reads the live page
    # through the Service: it renders the page's files from a checkout around the snapshots
    # the pod serves, so a front-end change shows on reload instead of after a release and a
    # landing.
    # The pod is pinned to daniel-server, so daniel-box's host arrives cross-node as
    # daniel-box's flannel.1 address, which `netpol_baseline_node_cidrs` leaves out on
    # purpose (k8s/vars.yml).
    # Were the pod on daniel-box, its host would arrive as cni0, which the baseline already
    # admits.
    # COST: a netpol cannot filter by HTTP method, so any process on daniel-box can also PUT
    # the notes. The route keeps its Authelia login; this admits one host address, never the
    # LAN.
    # The callers model (`netpol_from` / `netpol_fences`, shape in
    # scripts/renderer/builders/edge.py:networkpolicy) renders same-namespace `app:` peers only.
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
    # The callers model (`netpol_from` / `netpol_fences`, shape in
    # scripts/renderer/builders/edge.py:networkpolicy) renders one TCP port admitting same-namespace
    # `app:` peers, and its header rules out growing it to absorb another shape.
    # ROLLBACK LEVER: each bespoke policy renders allow-all when `netpol_baseline_enforced`
    # is false, since apply does not prune and `kubectl delete` is denied.
    return homelab_fence(
        ctx,
        "traefik",
        [
            # THE PORTS ARE POD PORTS (8000, 8443), not Service ports: a NetworkPolicy
            # matches after DNAT, so 80/443 would deny every in-cluster caller.
            # :8000 stays open: it is the http->https redirect entrypoint, and the probe's
            # control legs dial it.
            rule(ports=[port(8000)]),
            # Origin lock: :8443 admits only netpol_baseline_traefik_https_sources, so an
            # origin-direct client cannot skip Cloudflare's WAF and share one rate-limit
            # bucket. Authenticated Origin Pulls sits on top.
            # The pod CIDR is the WHOLE /16 on purpose: every pod here is a legitimate
            # caller, and host callers need no /32.
            # IPv4 only: an IPv6 ipBlock fences nothing in a single-stack cluster;
            # dual-stack needs the defaults filter removed.
            rule(
                fence_cidrs(ctx, "netpol_baseline_traefik_https_sources"),
                [port(8443)],
            ),
            # :8080: prometheus is cross-namespace.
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
    # The callers model (`netpol_from` / `netpol_fences`, shape in
    # scripts/renderer/builders/edge.py:networkpolicy) renders one TCP port admitting same-namespace
    # `app:` peers, and its header rules out growing it to absorb another shape.
    # Do not reach for `from_apps: []`: it renders `from:` as null, which admits every
    # source by accident rather than by statement.
    return homelab_fence(
        ctx, "valheim", [rule(ports=[port(2456, "UDP"), port(2457, "UDP")])]
    )


def wg_easy(ctx: Context) -> Manifest:
    """51820/UDP stays OPEN: clients dial from the internet and WireGuard authenticates by key, so an ipBlock is meaningless.

    51821/TCP: no rule; the baseline admits traefik and prometheus.
    VPN clients cannot reach cluster IPs (`peer-cluster-drop`), so no policy needs
    `app: wg-easy` as a peer.
    """
    # DECIDED: wg-easy's 51820/UDP listener is open to the internet, so this fence stays
    # bespoke.
    # The callers model (`netpol_from` / `netpol_fences`, shape in
    # scripts/renderer/builders/edge.py:networkpolicy) renders one TCP port admitting same-namespace
    # `app:` peers, and its header rules out growing it to absorb another shape.
    # Do not reach for `from_apps: []`: it renders `from:` as null, which admits every
    # source by accident rather than by statement.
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
    # The callers model (`netpol_from` / `netpol_fences`, shape in
    # scripts/renderer/builders/edge.py:networkpolicy) renders one TCP port admitting same-namespace
    # `app:` peers, and its header rules out growing it to absorb another shape.
    # Same opt-out selector as the homelab baseline, on this namespace's own scope variable.
    # Nothing here is exempt: every pod carries the opt-in label already, and the rule below
    # admits `podSelector: {}` — the whole namespace — so being selected changes nothing for
    # a pod that exists. What it changes is a pod added LATER, which is unfenced by default
    # under label scope and fenced by default under this one.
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
                    # Intra-namespace: grafana -> prometheus/loki/tempo, prometheus ->
                    # kube-state-metrics / the otel collector. This bare selector leans on
                    # the namespace being SOLE-TENANT: observability is the only role that
                    # renders into it (guarded by
                    # tests/k8s/rendered_properties/test_rendered_properties.py). A second
                    # role landing in the namespace would get free ingress to every
                    # already-fenced pod here with no policy change of its own.
                    # Enumerating each workload's pairwise edges would add review surface
                    # without adding a boundary; the boundary that matters is the namespace
                    # edge. A bare podSelector means observability only.
                    {"podSelector": {}},
                    *cidrs(ctx["netpol_baseline_obs_node_cidrs"]),
                ]
            )
        ],
        enforced=enabled(ctx, OBSERVABILITY_LEVER),
    )


def alertmanager_callers(ctx: Context) -> Manifest:
    """`app: loki-homelab` admits the ruler and nothing else (one container, no sidecar).

    Other callers come from the observability baseline.
    """
    # DECIDED: alertmanager-callers sits in the observability namespace and admits
    # loki-homelab and karma from the homelab namespace, so it stays bespoke.
    # The callers model (`netpol_from` / `netpol_fences`, shape in
    # scripts/renderer/builders/edge.py:networkpolicy) renders one TCP port admitting same-namespace
    # `app:` peers, and its header rules out growing it to absorb another shape.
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
    """Callers of THIS loki (observability): homelab-mcp via CLAUDE_LOKI_URL and airflow-task pods.

    otelq, tempo and otel-collector arrive on host loopback via the node-CIDR ipBlock peer;
    trimming it breaks otelq.
    """
    # DECIDED: loki-callers sits in the observability namespace and admits homelab-mcp and
    # airflow-task from the homelab namespace, so it stays bespoke.
    # The callers model (`netpol_from` / `netpol_fences`, shape in
    # scripts/renderer/builders/edge.py:networkpolicy) renders one TCP port admitting same-namespace
    # `app:` peers, and its header rules out growing it to absorb another shape.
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
    """Six callers: monitor-bridge, homepage, homelab-mcp, crowdsec-verify and airflow-task (homelab namespace), and the soak Job in flux-system (stable label `app: soak`).

    Headlamp's Prometheus plugin is not admitted by pod: it arrives via the API server proxy
    on the node-CIDR peer.
    """
    # DECIDED: prometheus-callers sits in the observability namespace and admits callers
    # from the homelab namespace and from flux-system, so it stays bespoke.
    # The callers model (`netpol_from` / `netpol_fences`, shape in
    # scripts/renderer/builders/edge.py:networkpolicy) renders one TCP port admitting same-namespace
    # `app:` peers, and its header rules out growing it to absorb another shape.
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
                        ),
                    ),
                    # The soak Job is ONE item (`app: soak` in flux-system); the label is on
                    # the POD template, not the Job.
                    namespaced("flux-system", app_selector("soak")),
                ],
                # Port 9090 is as fine as L3/L4 gets: safe only because Prometheus runs
                # without the admin, lifecycle and remote-write flags; adding one turns this
                # into a write grant for every caller.
                [port(9090)],
            )
        ],
    )


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "networkpolicy-alertmanager.yaml": [alertmanager_callers(ctx)],
        "networkpolicy-callers.yaml": callers(ctx),
        "networkpolicy-crowdsec-sidecars.yaml": crowdsec_sidecars(ctx),
        "networkpolicy-crowdsec.yaml": [crowdsec(ctx)],
        "networkpolicy-jellyfin.yaml": [jellyfin(ctx)],
        "networkpolicy-loki-homelab.yaml": [loki_homelab(ctx)],
        "networkpolicy-loki.yaml": [loki_callers(ctx)],
        "networkpolicy-mosquitto.yaml": [mosquitto(ctx)],
        "networkpolicy-netpol-sentinel.yaml": [netpol_sentinel(ctx)],
        "networkpolicy-nut.yaml": [nut(ctx)],
        "networkpolicy-observability.yaml": [observability_baseline(ctx)],
        "networkpolicy-pihole.yaml": [pihole(ctx)],
        "networkpolicy-prometheus.yaml": [prometheus_callers(ctx)],
        "networkpolicy-tft-assistant.yaml": [tft_assistant(ctx)],
        "networkpolicy-traefik.yaml": [traefik(ctx)],
        "networkpolicy-valheim.yaml": [valheim(ctx)],
        "networkpolicy-wg-easy.yaml": [wg_easy(ctx)],
        "networkpolicy.yaml": [homelab_baseline(ctx)],
    }


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """`netpol-baseline-verify`: the Job that proves the policies fence what they claim to.

    `netpol-baseline-verify` depends on `netpol-baseline-deferred`, so the Job starts once the
    deferred observability policies have applied.

    DECIDED: the spec carries a digest of every policy this builder writes, the deferred
    observability four included. Those are what the Job tests, and the role renders no
    Deployment whose roll could rename it. The target table renames it too, because the rows
    reach the spec as JSON. A fence another role renders, such as flux's `allow-egress` or a
    `netpol_role_owned` fence, does not rename the Job: reading it would be a cross-role
    lookup, which `lib.k8s_role_callers` reads as a dependency. Such a fence is re-verified at
    this role's next change.

    DECIDED: the readiness gate is an initContainer, not a step of the main container's
    script. It reads the API server, whose CA reaches `urlopen` through `SSL_CERT_FILE`. That
    variable replaces the image's CA bundle, so the liveness leg, which verifies littlelink's
    public certificate, could not run in the same container. The census admits no `ssl`
    import that would give each request its own context.

    The exempt-set check lists the `netpol-baseline-exempt` pods of each namespace whose scope
    lever is `namespace`. It runs after the apply, so drift fails this Job and the revision's
    soak acts on it. `tests/test_netpol_baseline_flux_gates.py` checks the levers at render
    time, because a post-apply Job sees only the render they already coerced.

    The caller census. The pod is `app: netpol-baseline-verify` and `netpol-probe: control`
    in `k8s_namespace`. It execs into nothing, and it dials:

    - kubernetes.default.svc:443, from the gate, for EndpointSlices and the exempt pods'
      metadata. The API server runs on the host network, where no NetworkPolicy selects it;
    - traefik:80, the control, which the `traefik` policy admits from every source;
    - speedtest:80, the sentinel, which the `netpol_sentinel` policy admits by the
      `netpol-probe: control` label this pod carries;
    - www.local.<domain>:443 through traefik, which admits `k3s_pod_cidr` on pod port 8443;
    - every `refused` row, each of which must refuse this pod, so no caller list may name
      `netpol-baseline-verify`;
    - pihole's DNS, reached through CoreDNS rather than from this pod.
    """
    name = "netpol-baseline-verify"
    namespace = ctx["k8s_namespace"]
    script = "netpol_baseline_verify.py"
    docs = ctx["manifests_documents"]
    configmap = script_configmap(
        namespace,
        name,
        {
            script: role_file(ctx, f"files/{script}", rstrip=False),
            "flux_job_connect.py": ctx["flux_job_connect"],
            "flux_job_parse.py": ctx["flux_job_parse"],
            "flux_job_verify.py": ctx["flux_job_verify"],
        },
    )
    policies = [
        *docs["networkpolicy.yaml"],
        *(
            doc
            for file in sorted(docs)
            if file != "networkpolicy.yaml"
            for doc in docs[file]
        ),
    ]
    render_digest8 = digest8(policies)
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
        # `manifests_rollout_timeout_default`.
        "activeDeadlineSeconds": 480,
        "template": {
            "metadata": {
                "labels": {
                    # No caller list in the repo names this label, so every `refused` row
                    # must refuse it.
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


def exempt_sets(ctx: Context) -> list[Manifest]:
    """One row per namespace whose baseline is namespace-scoped, for the exempt-set check."""
    levers = [
        (
            "netpol_baseline_scope",
            ctx["k8s_namespace"],
            "netpol_baseline_exempt_workloads",
        ),
        (
            "netpol_baseline_obs_scope",
            ctx["k8s_observability_namespace"],
            "netpol_baseline_obs_exempt_workloads",
        ),
    ]
    return [
        {"namespace": namespace, "variable": variable, "apps": sorted(ctx[variable])}
        for scope, namespace, variable in levers
        if ctx[scope] == "namespace"
    ]


def probe_rows(ctx: Context) -> tuple[list[Manifest], list[Manifest]]:
    """The gate's EndpointSlice targets and the legs' dials, from `netpol_baseline_probe_active`.

    A row with `service_port` dials the Service port, which maps to a different pod `port`.
    """
    gate_rows, leg_rows = [], []
    for target in ctx["netpol_baseline_probe_active"]:
        plane = target["plane"]
        target_ns = ctx["netpol_baseline_probe_namespaces"][plane]
        gate_rows.append(
            {"service": target["service"], "namespace": target_ns, "plane": plane}
        )
        if "expect" not in target:
            continue
        if "service_port" in target:
            port = target["service_port"]
        elif "port" in target:
            port = target["port"]
        else:
            port = entry_port(ctx["services"], target["service"])
        if plane == "flux-system":
            hint = (
                f"Either {target['policy']} no longer fences pod port {target['port']}, "
                "or another policy in flux-system admits this namespace. This role has no "
                "lever for either."
            )
        else:
            lever = (
                "netpol_baseline_enforced"
                if plane == "homelab"
                else "netpol_baseline_obs_enforced"
            )
            hint = (
                f"Either {lever} is false, the netpol-baseline label is missing from the "
                "target's POD TEMPLATE (spec.template.metadata.labels), or "
                f"{target['policy']} admits too much."
            )
        leg_rows.append(
            {
                "url": f"http://{target['service']}.{target_ns}.svc.cluster.local:{port}/",
                "expect": target["expect"],
                "policy": target["policy"],
                "hint": hint,
            }
        )
    return gate_rows, leg_rows


def verify_rbac(ctx: Context) -> list[Manifest]:
    """The verify Job's identity, and its read grant in each namespace the gate reads.

    The gate lists EndpointSlices in every namespace the target table dials, by label
    selector and never by name, so `list` alone. A namespace whose baseline is
    namespace-scoped also grants `list` on `pods`, for the exempt-set check. A `pods` list can
    return whole pod specs, env values included, and RBAC cannot narrow it to metadata. The
    script asks the API server for metadata only
    (`k8s/roles/netpol-baseline/files/netpol_baseline_verify.py:METADATA_ONLY`); the grant
    stays wider than that, which is a stated trade.
    """
    name = "netpol-baseline-verify"
    home = ctx["k8s_namespace"]
    pod_readers = [row["namespace"] for row in exempt_sets(ctx)]
    namespaces = sorted(
        {*ctx["netpol_baseline_probe_namespaces"].values(), *pod_readers}
    )
    docs: list[Manifest] = [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": name, "namespace": home},
        }
    ]
    for namespace in namespaces:
        rules = [
            {
                "apiGroups": ["discovery.k8s.io"],
                "resources": ["endpointslices"],
                "verbs": ["list"],
            }
        ]
        if namespace in pod_readers:
            rules.append({"apiGroups": [""], "resources": ["pods"], "verbs": ["list"]})
        meta = {"name": name, "namespace": namespace}
        docs += [
            {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "Role",
                "metadata": meta,
                "rules": rules,
            },
            {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "RoleBinding",
                "metadata": dict(meta),
                "roleRef": {
                    "apiGroup": "rbac.authorization.k8s.io",
                    "kind": "Role",
                    "name": name,
                },
                "subjects": [
                    {"kind": "ServiceAccount", "name": name, "namespace": home}
                ],
            },
        ]
    return docs
