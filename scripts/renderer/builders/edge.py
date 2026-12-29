"""The Services, IngressRoutes and caller fences of a role."""

from collections.abc import Mapping, Sequence
from typing import Any

from renderer.builders.role import Context, Manifest

# RFC 1918, carrier-grade NAT and link-local: every range a home network or a cloud's
# metadata service answers on.
PRIVATE_RANGES = [
    "10.0.0.0/8",
    "100.64.0.0/10",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.168.0.0/16",
]


def service(
    ctx: Context,
    name: str,
    port: int,
    port_name: str | None = None,
    extra_ports: Sequence[Mapping[str, Any]] = (),
    namespace: str | None = None,
) -> Manifest:
    """A ClusterIP Service `name`, selecting `app: <name>` on `port`.

    Args:
        ctx: The role's render context.
        name: The Service's name and the `app` label it selects.
        port: The Service port and the target port, which are one number.
        port_name: The port's name. None leaves it unnamed, unless `extra_ports` has a
            member: Kubernetes refuses a Service that mixes named and unnamed ports, so the
            port is then `http`.
        extra_ports: A sidecar's ports, each `{name, port}`.
        namespace: The Service's namespace. None is `k8s_namespace`.
    """
    primary: Manifest = {"port": port, "targetPort": port}
    if port_name or extra_ports:
        primary = {"name": port_name or "http", **primary}
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": name, "namespace": namespace or ctx["k8s_namespace"]},
        "spec": {
            "selector": {"app": name},
            "ports": [
                primary,
                *(
                    {"name": e["name"], "port": e["port"], "targetPort": e["port"]}
                    for e in extra_ports
                ),
            ],
        },
    }


def default_service(ctx: Context) -> Manifest:
    """The Service of the role's entry: its `name` and `port`.

    `service_port_name` on the entry names the port, and `service_extra_ports` adds a
    sidecar's ports.

    Raises:
        ValueError: The entry is `host_backed`. Such a Service has no selector, and
            `host_service` writes it.
    """
    entry = ctx["container_item"]
    if entry.get("host_backed"):
        raise ValueError(
            f"{entry['name']} is host_backed, and `host_service` writes its Service"
        )
    return service(
        ctx,
        entry["name"],
        entry["port"],
        entry.get("service_port_name"),
        entry.get("service_extra_ports") or (),
    )


def host_service(ctx: Context) -> list[Manifest]:
    """The Service of a `host_backed` entry, then the EndpointSlice that names the host.

    The backend is a process on daniel-box, not a pod, so the Service has no selector. The
    host's ufw must admit the port from the cluster, or Traefik answers 504 with the unit
    active.
    """
    entry = ctx["container_item"]
    name, port, namespace = entry["name"], entry["port"], ctx["k8s_namespace"]
    return [
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": name, "namespace": namespace},
            "spec": {"ports": [{"name": "http", "port": port, "targetPort": port}]},
        },
        {
            "apiVersion": "discovery.k8s.io/v1",
            "kind": "EndpointSlice",
            "metadata": {
                "name": f"{name}-host",
                "namespace": namespace,
                "labels": {"kubernetes.io/service-name": name},
            },
            "addressType": "IPv4",
            "ports": [{"name": "http", "port": port, "protocol": "TCP"}],
            "endpoints": [
                {
                    # Not `server_ip`: a host variable differs by render target.
                    "addresses": [ctx["k8s_node_client_ip"]],
                    "conditions": {"ready": True},
                }
            ],
        },
    ]


def networkpolicy(
    ctx: Context, name: str, port: int, from_apps: Sequence[str]
) -> Manifest:
    """A caller fence: pods labelled `app: <name>` admit each of `from_apps` on one TCP port.

    The policy adds to the namespace baseline, so `from_apps` lists only the callers the
    baseline does not already admit. A fence of any other shape stays in its role.

    Raises:
        ValueError: `from_apps` is empty, which Kubernetes reads as admitting every source.
    """
    if not from_apps:
        raise ValueError(
            f"the {name} fence names no caller, so it would admit every source"
        )
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        "spec": {
            "podSelector": {"matchLabels": {"app": name}},
            "policyTypes": ["Ingress"],
            "ingress": [
                {
                    "from": [
                        {"podSelector": {"matchLabels": {"app": app}}}
                        for app in from_apps
                    ],
                    "ports": [{"protocol": "TCP", "port": port}],
                }
            ],
        },
    }


def app_rule(app: str, port: int, namespace: str | None = None) -> Manifest:
    """A rule for `egress`: the pods labelled `app: <app>`, on one TCP port.

    Args:
        app: The `app` label of the pods to reach.
        port: The pod port, not the Service port.
        namespace: The pods' namespace. None is the policy's own.
    """
    peer: Manifest = {"podSelector": {"matchLabels": {"app": app}}}
    if namespace is not None:
        # Both selectors in one peer, so they AND; two peers would OR.
        peer = {
            "namespaceSelector": {
                "matchLabels": {"kubernetes.io/metadata.name": namespace}
            },
            **peer,
        }
    return {"to": [peer], "ports": [{"protocol": "TCP", "port": port}]}


def lan_route_rule() -> Manifest:
    """A rule for `egress`: every `.local.` name, over HTTPS.

    Those names resolve to Traefik's LAN address, and the pod's own node translates it to
    the Traefik pod. The rule therefore admits every route Traefik serves, each behind its
    own middlewares.
    """
    return app_rule("traefik", 8443)


def api_server_rule(ctx: Context) -> Manifest:
    """A rule for `egress`: the Kubernetes API server.

    The `kubernetes` Service translates to the control-plane node's own address, which no
    pod selector matches. The port keeps the node's other listeners out.
    """
    return {
        "to": [{"ipBlock": {"cidr": f"{ctx['k8s_node_client_ip']}/32"}}],
        "ports": [{"protocol": "TCP", "port": 6443}],
    }


def egress(
    ctx: Context, name: str, rules: Sequence[Manifest] = (), internet: bool = True
) -> Manifest:
    """An outbound policy: the only addresses pods labelled `app: <name>` can dial.

    The pods reach DNS, each of `rules`, and the public internet while `internet` is on.
    The internet rule leaves out every private range, so the LAN, the nodes, the pods and
    the Services need a rule of their own. kube-router matches a packet after it has
    translated a Service address, so a rule names pods and pod ports. The policy is separate
    from the pod's caller fence, because policies add up. kube-router starts to enforce it a
    few seconds after the pod starts (docs/adr/0009-networkpolicy-default-deny-ingress.md).

    Args:
        ctx: The role's render context.
        name: The `app` label of the pods, which also names the policy.
        rules: The private targets, each an egress rule such as `app_rule` returns.
        internet: Whether the pods reach public addresses, on every port.
    """
    dns = {
        "to": [
            {
                "namespaceSelector": {
                    "matchLabels": {"kubernetes.io/metadata.name": "kube-system"}
                },
                "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
            }
        ],
        "ports": [{"protocol": protocol, "port": 53} for protocol in ("UDP", "TCP")],
    }
    public = {"to": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": PRIVATE_RANGES}}]}
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": f"{name}-egress", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "podSelector": {"matchLabels": {"app": name}},
            "policyTypes": ["Egress"],
            "egress": [dns, *rules, *([public] if internet else [])],
        },
    }


def default_ingressroutes(
    ctx: Context,
    extra_middlewares: Sequence[str] = (),
    rate_limit: str = "rate-limit",
    native_lb: bool = False,
    public_middlewares: Sequence[str] = (),
    pre_auth_middlewares: Sequence[str] = (),
    sticky: bool = False,
) -> list[Manifest]:
    """The IngressRoutes of the role's entry: the `.local.` route, then the public ones.

    The entry's `hostname` is the host label, and its `name` when it has none. Each host
    route carries its rate limit and the Authelia forward-auth middleware, unless the entry
    carries `auth_exempt`. The public routes render while `k8s_public_route` is on and the
    entry does not set `public_route: false`. The public host route is a second object
    because its rate-limit keying and its TLS options differ, and each is per object. Each
    of the entry's `bridge_bypass_prefixes` then adds a public route for that path with no
    forward-auth, for callers that hold no session.

    Args:
        ctx: The role's render context.
        extra_middlewares: The role's own Middleware names, applied to each host route
            after the rate limit and Authelia.
        rate_limit: The host routes' rate-limit profile, as `ingressroutes` takes it. Each
            bypass route names its `-proxied` twin.
        native_lb: Send each host route to the Service's cluster IP, as `ingressroutes`
            does.
        public_middlewares: Middleware names applied after those on the public host route
            only, as `ingressroutes` takes them.
        pre_auth_middlewares: The role's own Middleware names, applied to each host route
            between the rate limit and Authelia, as `ingressroutes` takes them.
        sticky: Keep each browser on one pod, as `ingressroutes` does.
    """
    entry = ctx["container_item"]
    name, domain, namespace = entry["name"], ctx["domain"], ctx["k8s_namespace"]
    hostname = entry.get("hostname", name)
    public = ctx["k8s_public_route"] and entry.get("public_route", True)
    services = [{"name": name, "port": entry["port"]}]
    proxied = f"{rate_limit}-proxied"
    host_routes = ingressroutes(
        ctx,
        name,
        hostname,
        entry["port"],
        namespace,
        public,
        extra_middlewares,
        rate_limit,
        native_lb,
        public_middlewares,
        pre_auth_middlewares,
        sticky,
    )
    bypass_routes = [
        {
            "apiVersion": "traefik.io/v1alpha1",
            "kind": "IngressRoute",
            "metadata": {
                "name": f"{name}-public-{prefix.strip('/').replace('/', '-')}",
                "namespace": namespace,
            },
            "spec": {
                "entryPoints": ["https"],
                "routes": [
                    {
                        "kind": "Rule",
                        "match": f"Host(`{hostname}.{domain}`) && PathPrefix(`{prefix}`)",
                        "priority": 100,
                        "middlewares": [{"name": proxied}, {"name": "session-strip"}],
                        "services": services,
                    }
                ],
                # The public host route's option: Traefik disables every router of a
                # host whose routers name different options.
                "tls": route_tls(ctx, "cloudflare-origin-pull"),
            },
        }
        for prefix in (entry.get("bridge_bypass_prefixes") or () if public else ())
    ]
    return [*host_routes, *bypass_routes]


def ingressroutes(
    ctx: Context,
    name: str,
    hostname: str,
    port: int,
    namespace: str,
    public: bool,
    extra_middlewares: Sequence[str] = (),
    rate_limit: str = "rate-limit",
    native_lb: bool = False,
    public_middlewares: Sequence[str] = (),
    pre_auth_middlewares: Sequence[str] = (),
    sticky: bool = False,
    same_origin_only: bool = False,
) -> list[Manifest]:
    """The host routes to the Service `name`: the `.local.` route, then the public one.

    Each route carries its rate limit and the Authelia forward-auth middleware, unless the
    role's entry carries `auth_exempt`. The public route is a second object because its
    rate-limit keying and its TLS options differ, and each is per object.

    Args:
        ctx: The role's render context.
        name: The Service's name, which also names the routes.
        hostname: The host label, without the domain.
        port: The Service port.
        namespace: The namespace of the Service and the routes. A route outside
            `k8s_namespace` needs its own copy of each Middleware and TLSOption it names.
        public: Whether to write the public route.
        extra_middlewares: The role's own Middleware names, applied to each route after
            the rate limit and Authelia.
        rate_limit: A profile of `k8s/roles/traefik/builder_lib/middlewares.py:RATE_LIMIT_PROFILES`.
            The `.local.` route names it as given, and the public route its `-proxied` twin.
        native_lb: Send each route to the Service's cluster IP, so kube-proxy picks the
            endpoint. Traefik picks the pod itself by default and skips one that is not
            serving, whatever the Service's `publishNotReadyAddresses` says.
        public_middlewares: Middleware names applied after `extra_middlewares` on the
            public route only, such as an ipAllowList the `.local.` callers would fail.
        pre_auth_middlewares: The role's own Middleware names, applied to each route after
            the rate limit and before Authelia, such as one that deletes a request header
            Authelia's forward-auth would refuse.
        sticky: Set a cookie that keeps each browser on the pod that first answered it,
            until that pod stops serving. It has no effect with `native_lb`.
        same_origin_only: Match a request only when it has no `Origin` header or its route's
            own origin, WebSocket upgrades included.
    """
    domain = ctx["domain"]
    cookie = {"secure": True, "httpOnly": True, "sameSite": "lax"}
    service = {
        "name": name,
        "port": port,
        **({"nativeLB": True} if native_lb else {}),
        **({"sticky": {"cookie": cookie}} if sticky else {}),
    }
    routes = [(f"{hostname}.local.{domain}", rate_limit, "", "modern", [])]
    if public:
        routes.append(
            (
                f"{hostname}.{domain}",
                f"{rate_limit}-proxied",
                "-public",
                "cloudflare-origin-pull",
                [{"name": m} for m in public_middlewares],
            )
        )
    # DECIDED: no retry middleware in the default chain; a route has no per-route opt-out, and a
    # retry replays a POST body a terminating backend already consumed.
    middlewares = [
        *({"name": middleware} for middleware in pre_auth_middlewares),
        *_session_middlewares(ctx["container_item"]),
        *({"name": middleware} for middleware in extra_middlewares),
    ]
    return [
        {
            "apiVersion": "traefik.io/v1alpha1",
            "kind": "IngressRoute",
            "metadata": {"name": f"{name}{suffix}", "namespace": namespace},
            "spec": {
                "entryPoints": ["https"],
                "routes": [
                    {
                        "kind": "Rule",
                        **_host_match(host, same_origin_only),
                        "middlewares": [
                            {"name": limiter},
                            *middlewares,
                            *host_only,
                        ],
                        "services": [service],
                    }
                ],
                "tls": route_tls(ctx, tls_option),
            },
        }
        for host, limiter, suffix, tls_option, host_only in routes
    ]


def _session_middlewares(entry: Mapping[str, Any]) -> list[Manifest]:
    """What a host route of `entry` does with the sign-in cookie.

    A gated route names the `authelia` chain, which ends with `session-strip`. An
    `auth_exempt` one names the strip alone. The portal's routes name neither, because
    Authelia reads the cookie there.
    """
    if entry["name"] == "authelia":
        return []
    return [{"name": "session-strip" if "auth_exempt" in entry else "authelia"}]


def same_origin_clause(host: str) -> str:
    """The rule that matches a request with no `Origin` header, or with `host`'s own."""
    return f"(!HeaderRegexp(`Origin`, `.*`) || Header(`Origin`, `https://{host}`))"


def _host_match(host: str, same_origin_only: bool) -> Manifest:
    """A host route's `match`, with the `priority` that keeps its rank.

    Traefik ranks a route with no priority by the length of its rule, so the origin clause
    would put the host route above a path route of the same host at priority 100.
    """
    rule = f"Host(`{host}`)"
    if not same_origin_only:
        return {"match": rule}
    return {"match": f"{rule} && {same_origin_clause(host)}", "priority": len(rule)}


def monitoring_route(
    ctx: Context,
    path_prefix: str,
    client_cidrs: Sequence[str],
    door: str = "",
) -> Manifest:
    """The `.local.` route that lets a caller with no login session reach `path_prefix`.

    The route matches the entry's host, the prefix and the caller's address, and carries no
    forward-auth middleware. Its priority beats the entry's plain host route, which would
    send the caller to Authelia.

    Args:
        ctx: The role's render context.
        path_prefix: The path the caller reads, such as `/api/`.
        client_cidrs: The sources admitted. A pod arrives with its own address, and a host
            process as its node's `cni0` or `flannel.1` address.
        door: A suffix that names a second route of the same entry, such as `-push`, which
            has its own path and callers.

    Raises:
        ValueError: No client is admitted, which Traefik rejects as `&& ()`.
    """
    entry = ctx["container_item"]
    name = entry["name"]
    host = f"{entry.get('hostname', name)}.local.{ctx['domain']}"
    if not client_cidrs:
        raise ValueError("a monitoring route admits at least one client CIDR")
    # One ClientIP() per CIDR: a two-argument call 404s every source.
    clients = " || ".join(f"ClientIP(`{cidr}`)" for cidr in client_cidrs)
    return {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "IngressRoute",
        "metadata": {
            "name": f"{name}{door}-monitoring",
            "namespace": ctx["k8s_namespace"],
        },
        "spec": {
            "entryPoints": ["https"],
            "routes": [
                {
                    "kind": "Rule",
                    "match": f"Host(`{host}`) && PathPrefix(`{path_prefix}`) && ({clients})",
                    "priority": 100,
                    "middlewares": [{"name": "rate-limit"}, {"name": "session-strip"}],
                    "services": [{"name": name, "port": entry["port"]}],
                }
            ],
            "tls": route_tls(ctx, "modern"),
        },
    }


def route_tls(ctx: Context, option: str) -> Manifest:
    """A route's `tls` block, which is never omitted: without one the router is non-TLS.

    The resolver and the SAN set are explicit, because Traefik otherwise requests a
    certificate for each route's literal host.
    """
    resolver, domain = ctx["k8s_tls_cert_resolver"], ctx["domain"]
    if not resolver:
        return {"options": {"name": option}}
    return {
        "certResolver": resolver,
        # Never `default`, which Traefik reserves: naming it fails with `unknown TLS options`.
        "options": {"name": option},
        "domains": [{"main": domain, "sans": [f"*.{domain}", f"*.local.{domain}"]}],
    }
