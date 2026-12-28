"""traefik's two Services and the two IngressRoutes it serves from its own internal services."""

from renderer.builders import edge
from renderer.builders.role import Context, Manifest
from renderer.template_filters.scrape_jobs import metrics_port


def _internal_route(ctx: Context, name: str, route: Manifest) -> Manifest:
    return {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "IngressRoute",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        "spec": {
            "entryPoints": ["https"],
            "routes": [route],
            # Not boilerplate. An IngressRoute on the https entrypoint with no tls block becomes
            # a NON-TLS router and is never a candidate for an HTTPS request — it does not lose
            # a priority contest, it is not in the running at all. ENFORCED by
            # tests/k8s/edge/test_k8s_manifests_routes.py. Do not shorten to the file
            # provider's `tls: {}`; that shorthand is not IngressRoute syntax.
            "tls": edge.route_tls(ctx, "modern"),
        },
    }


def dashboard_route(ctx: Context) -> Manifest:
    """The Traefik dashboard's door: `traefik.local.<domain>` to `api@internal`.

    Not `edge.default_ingressroutes`, which emits `services[].name` + `port`, a k8s
    Service. The dashboard is Traefik's own internal service, reached by NAME with
    `kind: TraefikService` and NO port. With the default kind Traefik looks for a Service
    called `api@internal` in this namespace, finds nothing, and the route 404s as if it
    were absent. Neither pre-deploy gate catches that mistake, because IngressRoute is a CRD
    and `--dry-run` validates against a schema that accepts either kind: it is verified
    live or not at all.
    """
    return _internal_route(
        ctx,
        "traefik-dashboard",
        {
            "kind": "Rule",
            # DECIDED: LAN-only. The retired Docker router also matched the public host; this one
            # does not, because the dashboard lists every router and middleware on this edge.
            #
            # DECIDED: /api is deliberately NOT routed, and the dashboard SPA is knowingly
            # non-functional as a result, because `/api/http/routers` prints the livesync and
            # homelab-mcp tokens that the file-provider rules hold.
            "match": f"Host(`traefik.local.{ctx['domain']}`) && PathPrefix(`/dashboard`)",
            # rate-limit is per-router; default-headers is already global on the entrypoint.
            "middlewares": [{"name": "rate-limit"}, {"name": "authelia"}],
            # kind + absent port are both load-bearing.
            "services": [{"name": "api@internal", "kind": "TraefikService"}],
        },
    )


def edge_selfcheck_route(ctx: Context) -> Manifest:
    """The edge's own probe target: a route whose whole job is to prove Traefik built a routing table.

    If Traefik cannot load a plugin at boot, it keeps running with every plugin disabled, so
    `spec.plugin.bouncer` in the `crowdsec` Middleware resolves to "invalid middleware type",
    and the https entrypoint's middleware chain names that Middleware, which rejects EVERY
    router on the entrypoint. The pod stays 3/3 Ready with `/ping` answering 200 while every
    host in the homelab 404s.

    The startupProbe of the Deployment targets this route. It sits on the `https` entrypoint
    on purpose: that entrypoint's chain in the static config carries the `crowdsec`
    Middleware, so this router is rejected by exactly the failure the probe exists to catch,
    and the probe 404s instead of 200ing. Moving it to another entrypoint would leave the
    probe passing while detecting nothing. ENFORCED by
    tests/services/traefik/test_traefik_edge_selfcheck.py against the RENDERED manifests.

    `ping@internal` is Traefik's own ping handler, reached by name with `kind:
    TraefikService` and no port, the same shape and trap as the dashboard's `api@internal`.
    It is deliberately NOT a real backend: pointing the probe at an app would couple the
    edge's boot to that app being up, and a startupProbe failure restarts the edge.

    No Authelia: a 302 scores as probe success, but it makes an Authelia outage crashloop the
    ingress edge. The caller writes the route only with `traefik_k8s_manage_crowdsec`: with
    the flag false there is no plugin, no crowdsec Middleware and no failure mode. The
    response body is the literal `OK` Traefik's ping handler writes, so nothing about the
    fleet leaks through it.
    """
    return _internal_route(
        ctx,
        "traefik-edge-selfcheck",
        {
            "kind": "Rule",
            # Path-only, not Host(): a kubelet probe sends no SNI, so a Host() router answers it
            # 421 and the probe never passes, crashlooping the edge on the change it protects.
            "match": "PathPrefix(`/.well-known/traefik-edge-selfcheck`)",
            # kind + absent port are both load-bearing.
            "services": [{"name": "ping@internal", "kind": "TraefikService"}],
        },
    )


def service(ctx: Context) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {
            "name": "traefik",
            "namespace": ctx["k8s_namespace"],
            "annotations": {
                # Prefix metallb.io/, not deprecated metallb.universe.tf/: it claims the VIP from
                # the pool. A wrong key is silent: it auto-assigns;
                # TraefikIngressAddressNotPinned checks the result.
                "metallb.io/loadBalancerIPs": ctx["k3s_metallb_ingress_vip"]
            },
        },
        "spec": {
            "type": "LoadBalancer",
            # A security control: under Cluster every client arrives as cni0's address, which
            # Authelia's RFC1918 rules score as LAN. Local preserves the real client address.
            "externalTrafficPolicy": "Local",
            # Node address as a second front door: the router forwards only to DHCP/ARP devices,
            # not the VIP. Comes from k8s_primary_node because the forward follows whichever node
            # owns this IP.
            "externalIPs": [ctx["hosts"][ctx["k8s_primary_node"]]["server_ip"]],
            "allocateLoadBalancerNodePorts": False,
            "selector": {"app": "traefik"},
            # Flux owns the allocated value here, so dropping `nodePort` releases it. Dropping an
            # unowned one leaves it in place.
            "ports": [
                {"name": "http", "port": 80, "targetPort": "http", "nodePort": 31314},
                {
                    "name": "https",
                    "port": 443,
                    "targetPort": "https",
                    "nodePort": 30938,
                },
            ],
        },
    }


def metrics_service(ctx: Context) -> Manifest:
    """Traefik's metrics Service, separate on purpose.

    8080 on the LoadBalancer would expose metrics and api@internal on the VIP. `targetPort`
    is the default of Traefik's auto-created `traefik` entrypoint (:8080).
    """
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "traefik-metrics", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "selector": {"app": "traefik"},
            "ports": [
                {
                    "name": "metrics",
                    "port": metrics_port(ctx["services"], "traefik-k8s"),
                    "targetPort": 8080,
                }
            ],
        },
    }
