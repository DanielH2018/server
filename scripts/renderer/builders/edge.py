"""The Service and IngressRoutes a role takes from its `k8s/services.yml` entry.

`k8s/templates/service-default.yaml.j2` and `ingressroute-default.yaml.j2` hold the same
shapes for the roles that still render templates.
`scripts/renderer/tests/builder/test_builder_shapes_match_templates.py` holds each function
to its template, for every role that takes the default.
"""

from renderer.builders.role import Context, Manifest


def default_service(ctx: Context) -> Manifest:
    """The ClusterIP Service of the role's entry: its `name`, selecting `app: <name>` on `port`.

    `service_port_name` on the entry names the port. `service_extra_ports`, a list of
    `{name, port}`, adds a sidecar's ports and names the primary port `http` when it has no
    name, because Kubernetes refuses a Service that mixes named and unnamed ports.

    Raises:
        ValueError: The entry is `host_backed`. Such a Service has no selector, and no
            builder shape writes it.
    """
    entry = ctx["container_item"]
    name, port = entry["name"], entry["port"]
    if entry.get("host_backed"):
        raise ValueError(
            f"{name} is host_backed, and no builder shape writes its Service"
        )
    port_name = entry.get("service_port_name")
    extra_ports = entry.get("service_extra_ports") or []
    primary: Manifest = {"port": port, "targetPort": port}
    if port_name or extra_ports:
        primary = {"name": port_name or "http", **primary}
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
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


def default_ingressroutes(ctx: Context) -> list[Manifest]:
    """The IngressRoutes of the role's entry: the `.local.` route, then the public one.

    The entry's `hostname` is the host label, and its `name` when it has none. Each route
    carries its rate limit and the Authelia forward-auth middleware, unless the entry carries
    `auth_exempt`. The public route renders while `k8s_public_route` is on and the entry does
    not set `public_route: false`. It is a second object because its rate-limit keying and
    its TLS options differ, and each is per object.
    """
    entry = ctx["container_item"]
    name, domain = entry["name"], ctx["domain"]
    hostname = entry.get("hostname", name)
    routes = [(f"{hostname}.local.{domain}", "rate-limit", "", "modern")]
    if ctx["k8s_public_route"] and entry.get("public_route", True):
        routes.append(
            (
                f"{hostname}.{domain}",
                "rate-limit-proxied",
                "-public",
                "cloudflare-origin-pull",
            )
        )
    middlewares = [] if "auth_exempt" in entry else [{"name": "authelia"}]
    return [
        {
            "apiVersion": "traefik.io/v1alpha1",
            "kind": "IngressRoute",
            "metadata": {"name": name + suffix, "namespace": ctx["k8s_namespace"]},
            "spec": {
                "entryPoints": ["https"],
                "routes": [
                    {
                        "kind": "Rule",
                        "match": f"Host(`{host}`)",
                        "middlewares": [{"name": limiter}, *middlewares],
                        "services": [{"name": name, "port": entry["port"]}],
                    }
                ],
                "tls": _tls(ctx, tls_option),
            },
        }
        for host, limiter, suffix, tls_option in routes
    ]


def _tls(ctx: Context, option: str) -> Manifest:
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
