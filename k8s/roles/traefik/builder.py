"""traefik's manifests: the ingress edge, its RBAC, its config and its own routes.

Three switches choose the files. `traefik_k8s_manage_crowdsec` adds the bouncer's Secret, the
real-IP plugin and the edge self-check route, `traefik_k8s_manage_acme` the Cloudflare token
Secret, and `traefik_k8s_manage_livesync_gate` the file-provider gate Secret. The tag prunes,
so a switch turned off makes Flux delete the objects it stopped writing.
"""

from lib.guard_jinja_env import ansible_bool
from renderer.builders.role import Context, Manifest
from renderer.builders.route_copies import origin_pull_ca_secret

from .builder_lib.configs import (
    cloudflare_token,
    crowdsec_secret,
    livesync_gate,
    realip_plugin,
    static_config,
)
from .builder_lib.deployment import deployment
from .builder_lib.middlewares import edge_middlewares
from .builder_lib.rbac import service_account_and_binding, watched_rbac
from .builder_lib.routes import (
    dashboard_route,
    edge_selfcheck_route,
    metrics_service,
    service,
)


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    with_crowdsec = ansible_bool(ctx["traefik_k8s_manage_crowdsec"])
    files = {
        # One file, so a single apply moves the cluster and namespaced halves together.
        "rbac.yaml": watched_rbac(ctx),
        "rbac-binding.yaml": service_account_and_binding(ctx),
        "static-config.yaml": [static_config(ctx)],
        "dynamic.yaml": edge_middlewares(ctx, with_crowdsec),
        "deployment.yaml": [deployment(ctx)],
        "service.yaml": [service(ctx)],
        "metrics-service.yaml": [metrics_service(ctx)],
        "dashboard-ingressroute.yaml": [dashboard_route(ctx)],
        # A Secret: the only shape `clientAuth.secretNames` reads. The CA content is public.
        "origin-pull-secret.yaml": [origin_pull_ca_secret(ctx, ctx["k8s_namespace"])],
    }
    if with_crowdsec:
        files |= {
            "edge-selfcheck-ingressroute.yaml": [edge_selfcheck_route(ctx)],
            "cloudflare-realip-plugin.yaml": [realip_plugin(ctx)],
            "crowdsec-secret.yaml": [crowdsec_secret(ctx)],
        }
    if ansible_bool(ctx["traefik_k8s_manage_acme"]):
        files["cf-token-secret.yaml"] = [cloudflare_token(ctx)]
    if ansible_bool(ctx["traefik_k8s_manage_livesync_gate"]):
        files["livesync-gate-secret.yaml"] = [livesync_gate(ctx)]
    return files
