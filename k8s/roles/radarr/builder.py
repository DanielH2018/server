"""radarr's manifests, and arr-notification's seed Job Flux runs in `radarr-verify`."""

from renderer.builders import edge, servarr
from renderer.builders.payload import role_file
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest8 import digest8
from renderer.renderer_lib.digest_job import digest_job, verify_sa
from renderer.template_filters.homepage_tiles import netpol_callers

# Sized from boots measured once the image carried its mods: 21-31 s from pod start to Ready,
# none of them after an image bump. The budget is `servarr.deployment`'s 180s startupProbe
# window plus 180s for what precedes the container: Recreate's 30s termination grace, Longhorn
# detaching and reattaching the RWO claim, and a cold pull of the rebuilt image after a bump.
ROLLOUT_TIMEOUT = "360s"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    entry = ctx["container_item"]
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        # Host traffic arrives as a cni0 or flannel.1 address, depending on traefik's node.
        # The bridge's own LAN address never reaches this route.
        "ingressroute-monitoring.yaml": [
            edge.monitoring_route(
                ctx,
                "/api/v3/queue",
                [*ctx["k3s_cni0_gateways"], *ctx["k3s_flannel_node_ips"]],
                include_bridge_ip=False,
            )
        ],
        # Keep traefik listed: it covers a pod lacking the baseline label, which only this
        # policy selects. prowlarr syncs indexers into radarr over the ClusterIP, so fencing
        # it out fails silently.
        "networkpolicy.yaml": [
            edge.networkpolicy(ctx, entry["name"], entry["port"], netpol_callers(entry))
        ],
        "service.yaml": [edge.default_service(ctx)],
    }


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """The Jobs of `radarr-verify`, which Flux applies once `radarr` is Ready.

    The seed Job's spec carries a digest of radarr's Deployment, so every revision that rolls
    radarr renames the Job and Flux runs it again.
    """
    return {
        "notification.yaml": notification(ctx, digest8([deployment(ctx)])),
        # No Role: the Job reads radarr's API over the pod network and execs into no pod.
        "rbac.yaml": [verify_sa(ctx, "radarr-verify")],
    }


def notification(ctx: Context, deployment_digest8: str) -> list[Manifest]:
    """arr-notification's webhook Secret and seed Job."""
    seed = servarr.notification_seed(
        ctx,
        role_file(ctx, "defaults/main.yml", role="arr-notification"),
        role_file(ctx, "files/seed_arr_notification.py", role="arr-notification"),
        deployment_digest8,
    )
    return [
        servarr.notification_secret(ctx),
        *digest_job(
            ctx,
            seed.name,
            seed.script,
            seed.script_text,
            seed.head,
            seed.env,
            sa=seed.sa,
            container=seed.container,
            annotations=seed.annotations,
        ),
    ]


def deployment(ctx: Context) -> Manifest:
    return servarr.deployment(
        ctx,
        "radarr",
        exportarr_image=ctx["radarr_k8s_exportarr_image"],
        rollout_timeout=ROLLOUT_TIMEOUT,
        log_level=ctx["radarr_k8s_log_level"],
        log_rotate=ctx["radarr_k8s_log_rotate"],
        config_claim=ctx["radarr_k8s_claim"],
        media_claim=ctx["radarr_k8s_media_claim"],
        cpu_limit=ctx["radarr_k8s_cpu_limit"],
        mem_limit=ctx["radarr_k8s_mem_limit"],
        cpu_request=ctx["radarr_k8s_cpu_request"],
        mem_request=ctx["radarr_k8s_mem_request"],
    )
