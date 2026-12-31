"""sonarr's manifests, and the verify Job Flux runs in `sonarr-verify`."""

from renderer.builders import edge, servarr, workload
from renderer.builders.payload import role_scripts
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest8 import digest8
from renderer.renderer_lib.digest_job import digest_job, verify_sa
from renderer.template_filters.homepage_tiles import netpol_callers

VERIFY_SA = "sonarr-verify"

# The budget is `servarr.deployment`'s 180s startupProbe window plus 180s for what precedes the
# container: Recreate's 30s termination grace, Longhorn detaching and reattaching the RWO claim, and
# a cold pull of the rebuilt image after a bump.
ROLLOUT_TIMEOUT = "360s"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    entry = ctx["container_item"]
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        # The fence lists sonarr's direct pod-to-ClusterIP callers, from `netpol_from` on its
        # `k8s/services.yml` entry. Two of them are easy to drop by mistake:
        # - traefik looks redundant beside the baseline. It keeps this policy's caller set
        #   whole for a pod that lacks the baseline label, or if the baseline's traefik rule
        #   is ever port-scoped.
        # - prowlarr is the reverse direction: its Application Sync POSTs indexer definitions
        #   into sonarr. Fenced out, sonarr keeps stale indexers and nothing alerts.
        "networkpolicy.yaml": [
            edge.networkpolicy(ctx, entry["name"], entry["port"], netpol_callers(entry))
        ],
        "service.yaml": [service(ctx)],
    }


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """The Job of `sonarr-verify`, which Flux applies once `sonarr` is Ready.

    The Job's spec carries a digest of sonarr's Deployment, so every revision that rolls
    sonarr renames the Job and Flux runs it again.
    """
    digest = digest8([deployment(ctx)])
    return {
        "job.yaml": verify_job(ctx, digest),
        # No Role: the Job reads sonarr's API over the pod network and execs into no pod.
        "rbac.yaml": [verify_sa(ctx, VERIFY_SA)],
    }


def deployment(ctx: Context) -> Manifest:
    return servarr.deployment(
        ctx,
        "sonarr",
        rollout_timeout=ROLLOUT_TIMEOUT,
        config_claim=ctx["sonarr_k8s_claim"],
        # The seeded database's root folder is `/data/media/tv`, under this claim's mount.
        media_claim=ctx["sonarr_k8s_media_claim"],
        cpu_limit=ctx["sonarr_k8s_cpu_limit"],
        mem_limit=ctx["sonarr_k8s_mem_limit"],
        cpu_request=ctx["sonarr_k8s_cpu_request"],
        mem_request=ctx["sonarr_k8s_mem_request"],
        # Only sonarr's episode collector has series to publish.
        additional_metrics=True,
    )


def service(ctx: Context) -> Manifest:
    """sonarr's Service, the default one with its ClusterIP pinned."""
    default = edge.default_service(ctx)
    # DECIDED: the ClusterIP stays pinned, although nothing calls Sonarr by address, because a
    # replaced Service drops every caller for a moment. Drop the pin only after the operator has
    # shown on the live API server that an apply without it keeps the address.
    spec = {"clusterIP": ctx["sonarr_k8s_cluster_ip"], **default["spec"]}
    return {**default, "spec": spec}


def _api_env(ctx: Context) -> list[Manifest]:
    entry = ctx["container_item"]
    host = f"{entry['name']}.{ctx['k8s_namespace']}.svc.cluster.local"
    return [
        {"name": "SONARR_URL", "value": f"http://{host}:{entry['port']}"},
        # DECIDED: the API key comes from `sonarr-exportarr`, the Secret sonarr's own render already
        # holds, not from a Secret in `sonarr-verify`, which would make `sonarr-verify` substitute a
        # value `sonarr` already applies.
        workload.secret_env("SONARR_API_KEY", "sonarr-exportarr", "api_key"),
    ]


def verify_job(ctx: Context, deployment_digest8: str) -> list[Manifest]:
    """The verify Job, which proves the library loaded and Maintainerr's reads still answer.

    DECIDED: Maintainerr's read contract is checked here, not in a maintainerr verify Job, because
    this Job re-runs on every sonarr bump, where a maintainerr Job would run only when Maintainerr
    rolls.
    """
    return digest_job(
        ctx,
        "sonarr-verify",
        role_scripts(ctx, "files/sonarr_verify.py"),
        # No retry: a flaky check fails rather than passing on a second try.
        {"backoffLimit": 0, "activeDeadlineSeconds": 300},
        [
            *_api_env(ctx),
            {"name": "SONARR_DEPLOYMENT_DIGEST8", "value": deployment_digest8},
        ],
    )
