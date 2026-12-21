"""longhorn-ui's manifests: the route to the upstream Longhorn UI and what the route names."""

from renderer.builders import edge
from renderer.builders.role import Context, Manifest
from renderer.builders.route_copies import route_copies


# The entry's `port` is the upstream longhorn-frontend Service's, which the `longhorn` role's
# vendored `files/upstream/longhorn.yaml` installs.
OMITTED_DEFAULTS = ["service.yaml"]


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    entry = ctx["container_item"]
    return {
        # `longhorn-frontend` is the upstream Service. `public=False`: the UI deletes
        # volumes and backups, and only the authelia middleware gates it.
        "ingressroute.yaml": edge.ingressroutes(
            ctx,
            "longhorn-frontend",
            entry["hostname"],
            entry["port"],
            ctx["k8s_longhorn_namespace"],
            public=False,
        ),
        "middlewares.yaml": route_copies(
            ctx, ctx["k8s_longhorn_namespace"], public=False
        ),
    }
