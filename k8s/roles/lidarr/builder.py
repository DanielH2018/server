"""lidarr's manifests, and the seed Jobs Flux runs in `lidarr-verify`."""

import json

from renderer.builders import edge, servarr, workload
from renderer.builders.payload import role_file
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest8 import digest8
from renderer.renderer_lib.digest_job import digest_job, verify_sa
from renderer.template_filters.homepage_tiles import netpol_callers

VERIFY_SA = "lidarr-verify"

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
        "networkpolicy.yaml": [
            edge.networkpolicy(ctx, entry["name"], entry["port"], netpol_callers(entry))
        ],
        "service.yaml": [edge.default_service(ctx)],
    }


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """The Jobs of `lidarr-verify`, which Flux applies once `lidarr` is Ready.

    Each Job's spec carries a digest of lidarr's Deployment, so every revision that rolls
    lidarr renames the Job and Flux runs it again.
    """
    digest = digest8([deployment(ctx)])
    return {
        "notification.yaml": notification(ctx, digest),
        "quality-profiles.yaml": quality_profiles_job(ctx, digest),
        # No Role: the Jobs read lidarr's API over the pod network and exec into no pod.
        "rbac.yaml": [verify_sa(ctx, VERIFY_SA)],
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
        "lidarr",
        exportarr_image=ctx["lidarr_k8s_exportarr_image"],
        rollout_timeout=ROLLOUT_TIMEOUT,
        log_level=ctx["lidarr_k8s_log_level"],
        log_rotate=ctx["lidarr_k8s_log_rotate"],
        # The seeded database's root folder is `/data/media/music`, under this claim's mount.
        config_claim=ctx["lidarr_k8s_claim"],
        media_claim=ctx["lidarr_k8s_media_claim"],
        cpu_limit=ctx["lidarr_k8s_cpu_limit"],
        mem_limit=ctx["lidarr_k8s_mem_limit"],
        cpu_request=ctx["lidarr_k8s_cpu_request"],
        mem_request=ctx["lidarr_k8s_mem_request"],
        api_key_secret="lidarr-exportarr",
        mediacover_dest=ctx["lidarr_k8s_mediacover_dir"],
        backups_claim=ctx["lidarr_k8s_backups_claim"],
    )


def quality_profiles_job(ctx: Context, deployment_digest8: str) -> list[Manifest]:
    """The seed Job that declares lidarr's quality and release profiles and album releases.

    DECIDED: the profiles come from `lidarr_quality_profiles` and
    `lidarr_release_ignored_terms` in this role's defaults, each passed as one JSON env
    value. The script holds no profile, so changing what lidarr allows is an edit to that
    one list, and it renames the Job.

    DECIDED: the API key comes from `lidarr-exportarr`, which lidarr's own render applies, as
    the Discord seed's does. A Secret in `lidarr-verify` would make that Kustomization
    substitute for a value `lidarr` already applies.
    """
    entry = ctx["container_item"]
    script = "seed_lidarr_quality_profiles.py"
    host = f"{entry['name']}.{ctx['k8s_namespace']}.svc.cluster.local"
    return digest_job(
        ctx,
        "lidarr-quality-profiles-seed",
        script,
        role_file(ctx, f"files/{script}", rstrip=False),
        # Under the 600s every `<tag>-verify` Kustomization waits. Seven profile calls, then
        # per listed album a read and at most one write. After a release switch, up to 240s
        # waiting on Lidarr's rescan (`RESCAN_WAIT`). Then an unmapped-file list and, while
        # Lidarr lists one, an artist read per album; an album whose artist folder holds one
        # adds a folder scan (60s timeout), a track read and an import.
        {"backoffLimit": 1, "activeDeadlineSeconds": 540},
        [
            # The script appends /api/v1.
            {"name": "LIDARR_URL", "value": f"http://{host}:{entry['port']}"},
            workload.secret_env("LIDARR_API_KEY", "lidarr-exportarr", "api_key"),
            {
                "name": "LIDARR_QUALITY_PROFILES",
                "value": json.dumps(ctx["lidarr_quality_profiles"]),
            },
            {
                "name": "LIDARR_RELEASE_IGNORED_TERMS",
                "value": json.dumps(ctx["lidarr_release_ignored_terms"]),
            },
            {
                "name": "LIDARR_ALBUM_RELEASES",
                "value": json.dumps(ctx["lidarr_album_releases"]),
            },
            {"name": "LIDARR_DEPLOYMENT_DIGEST8", "value": deployment_digest8},
        ],
        sa=VERIFY_SA,
        configmap="lidarr-quality-seed",
        container="seed",
        annotations={
            "homelab/job-kind": "mutation",
            "homelab/rerun-safe": "k8s/roles/lidarr/tests/test_seed_lidarr_job.py"
            "::test_a_second_run_changes_nothing",
        },
    )
