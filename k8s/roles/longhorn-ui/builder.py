"""longhorn-ui's manifests: the routes to the upstream Longhorn UI, and the name they dial."""

from renderer.builders import edge
from renderer.builders.role import Context, Manifest


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    entry = ctx["container_item"]
    name, port = entry["name"], entry["port"]
    return {
        # `public=False`: the UI deletes volumes and backups, and only the authelia
        # middleware gates it.
        "ingressroute.yaml": [
            *edge.ingressroutes(
                ctx,
                name,
                entry["hostname"],
                port,
                ctx["k8s_namespace"],
                public=False,
                same_origin_only=True,
            ),
            nodes_read_route(ctx),
        ],
        # An alias, so the route stays in a namespace Traefik already watches. Traefik follows
        # it because the static config sets `allowExternalNameServices`.
        "service.yaml": [
            {
                "apiVersion": "v1",
                "kind": "Service",
                "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
                "spec": {
                    "type": "ExternalName",
                    "externalName": (
                        f"longhorn-frontend.{ctx['k8s_longhorn_namespace']}"
                        ".svc.cluster.local"
                    ),
                    "ports": [{"port": port}],
                },
            }
        ],
    }


def nodes_read_route(ctx: Context) -> Manifest:
    """The `.local.` route that lets a pod GET the node list with no sign-in.

    Homepage's Longhorn widget reads it for its disk figures. The match is one method and one
    exact path, because every other path under `/v1` belongs to the manager's whole API. The
    source is the whole pod range, because homepage runs on more than one node.
    """
    entry = ctx["container_item"]
    host = f"{entry['hostname']}.local.{ctx['domain']}"
    return {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "IngressRoute",
        "metadata": {
            "name": f"{entry['name']}-monitoring",
            "namespace": ctx["k8s_namespace"],
        },
        "spec": {
            "entryPoints": ["https"],
            "routes": [
                {
                    "kind": "Rule",
                    "match": (
                        f"Host(`{host}`) && Method(`GET`) && Path(`/v1/nodes`)"
                        f" && ClientIP(`{ctx['k3s_pod_cidr']}`)"
                    ),
                    "priority": 100,
                    "middlewares": [{"name": "rate-limit"}, {"name": "session-strip"}],
                    "services": [{"name": entry["name"], "port": entry["port"]}],
                }
            ],
            "tls": edge.route_tls(ctx, "modern"),
        },
    }
