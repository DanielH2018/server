"""longhorn-ui's manifests: the route to the upstream Longhorn UI, and the name it dials."""

from renderer.builders import edge
from renderer.builders.role import Context, Manifest


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    entry = ctx["container_item"]
    name, port = entry["name"], entry["port"]
    return {
        # `public=False`: the UI deletes volumes and backups, and only the authelia
        # middleware gates it.
        "ingressroute.yaml": edge.ingressroutes(
            ctx, name, entry["hostname"], port, ctx["k8s_namespace"], public=False
        ),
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
