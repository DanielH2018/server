"""sonarr's manifests, and the verify and seed Jobs Flux runs in `sonarr-verify`."""

import json
from collections.abc import Mapping, Sequence

from renderer.builders import edge, job, servarr, workload
from renderer.builders.payload import role_file
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest8 import configmap_digest8, job_spec_digest8
from renderer.template_filters.homepage_tiles import netpol_callers

VERIFY_SA = "sonarr-verify"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    entry = ctx["container_item"]
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "ingressroute-monitoring.yaml": [monitoring_route(ctx)],
        # The fence lists sonarr's direct pod-to-ClusterIP callers, from `netpol_from` on its
        # `k8s/services.yml` entry. Four of them are easy to drop by mistake:
        # - traefik looks redundant beside the baseline. It keeps this policy's caller set
        #   whole for a pod that lacks the baseline label, or if the baseline's traefik rule
        #   is ever port-scoped.
        # - bazarr names sonarr by bare name in its own database, so no search finds the
        #   caller. Without it subtitle fetching breaks with no alert.
        # - prowlarr is the reverse direction: its Application Sync POSTs indexer definitions
        #   into sonarr. Fenced out, sonarr keeps stale indexers and nothing alerts.
        # - homepage's widget reads /api/v3/queue over the ClusterIP, because the public
        #   route is Authelia-gated. `homepage_widget: true` on the entry adds it.
        "networkpolicy.yaml": [
            edge.networkpolicy(ctx, entry["name"], entry["port"], netpol_callers(entry))
        ],
        "service.yaml": [service(ctx)],
    }


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """The Jobs of `sonarr-verify`, which Flux applies once `sonarr` is Ready.

    Each Job's spec carries a digest of sonarr's Deployment, so every revision that rolls
    sonarr renames the Job and Flux runs it again.
    """
    digest = job.digest8([deployment(ctx)])
    seed = servarr.notification_seed(
        ctx,
        role_file(ctx, "defaults/main.yml", role="arr-notification"),
        role_file(ctx, "files/seed_arr_notification.py", role="arr-notification"),
        digest,
    )
    return {
        "job.yaml": verify_job(ctx, digest),
        "notification.yaml": [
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
        ],
        # No Role: the Jobs read sonarr's API over the pod network and exec into no pod.
        "rbac.yaml": [job.verify_sa(ctx, VERIFY_SA)],
        "release-profile.yaml": release_profile_job(ctx, digest),
    }


def deployment(ctx: Context) -> Manifest:
    return servarr.deployment(
        ctx,
        "sonarr",
        image=ctx["sonarr_k8s_image"],
        exportarr_image=ctx["sonarr_k8s_exportarr_image"],
        rollout_timeout=ctx["sonarr_k8s_rollout_timeout"],
        log_level=ctx["sonarr_k8s_log_level"],
        log_rotate=ctx["sonarr_k8s_log_rotate"],
        docker_mods=ctx["sonarr_k8s_docker_mods"],
        config_claim=ctx["sonarr_k8s_claim"],
        # The seeded database's root folder is `/data/media/tv`, under this claim's mount.
        media_claim=ctx["sonarr_k8s_media_claim"],
        cpu_limit=ctx["sonarr_k8s_cpu_limit"],
        mem_limit=ctx["sonarr_k8s_mem_limit"],
        cpu_request=ctx["sonarr_k8s_cpu_request"],
        mem_request=ctx["sonarr_k8s_mem_request"],
        # Only sonarr's episode collector has series to publish.
        additional_metrics=True,
        # fake-remux on daniel-box calls the pinned ClusterIP as Host.
        allowed_hosts_extra=ctx["sonarr_k8s_cluster_ip"],
    )


def monitoring_route(ctx: Context) -> Manifest:
    # Host traffic arrives as a cni0 or flannel.1 address, depending on traefik's node. The
    # bridge's own LAN address never reaches this route.
    return edge.monitoring_route(
        ctx,
        "/api/v3/queue",
        [*ctx["k3s_cni0_gateways"], *ctx["k3s_flannel_node_ips"]],
        include_bridge_ip=False,
    )


def service(ctx: Context) -> Manifest:
    """sonarr's Service, the default one with its ClusterIP pinned."""
    default = edge.default_service(ctx)
    # DECIDED: the ClusterIP is pinned, because daniel-box's host package renders it literally
    # into the fake-remux config (H7.37). An auto-assigned address would change on a Service
    # recreate and strand the reconciler on a value nothing re-resolves. The package's copy is
    # `fake_remux_sonarr_cluster_ip` in hosts/components/fake-remux/defaults/main.yml, and
    # hosts/lib/tests/host_baselines/test_h737_box_components.py pins the two together.
    spec = {"clusterIP": ctx["sonarr_k8s_cluster_ip"], **default["spec"]}
    return {**default, "spec": spec}


def _api_env(ctx: Context) -> list[Manifest]:
    entry = ctx["container_item"]
    host = f"{entry['name']}.{ctx['k8s_namespace']}.svc.cluster.local"
    return [
        {"name": "SONARR_URL", "value": f"http://{host}:{entry['port']}"},
        # DECIDED: the API key comes from `sonarr-exportarr`, the Secret sonarr's own render
        # already holds, not from a Secret in `sonarr-verify`. A Job spec cannot carry a
        # `${...}` placeholder, and a Secret there would make `sonarr-verify` substitute,
        # which needs `substituteFrom` and the `cluster-vars` edge for a value `sonarr`
        # already applies. `sonarr-verify` starts only once `sonarr` is applied and Ready, so
        # the Secret exists. k8s/roles/sonarr/tests/test_sonarr_verify.py fails if that
        # Secret or key goes away.
        workload.secret_env("SONARR_API_KEY", "sonarr-exportarr", "api_key"),
    ]


def digest_job(
    ctx: Context,
    name: str,
    script: str,
    script_text: str,
    head: Mapping[str, int],
    env: Sequence[Manifest],
    *,
    sa: str | None = None,
    container: str = "verify",
    annotations: Mapping[str, str] = job.VERIFY_KIND,
    verify_legs: bool = False,
) -> list[Manifest]:
    """A script's ConfigMap and the Job that runs it, each named by a digest of its content.

    The ConfigMap's name ends in the digest of its data and the Job's in the digest of its
    spec, which names the ConfigMap. A Job's pod template is immutable, so a change to the
    script or the spec makes a Job with another name, and Flux runs it. The role names both
    here, because the secret-use check refuses `renderer.builders.job` hashing a spec that
    may carry text a parameter was written into.
    """
    data = job.script_data(ctx, script, script_text, verify_legs)
    configmap = f"{name}-{configmap_digest8({'data': data})}"
    spec = job.pod_spec(
        ctx, script, configmap, head, env, sa=sa or name, container=container
    )
    return job.documents(
        ctx,
        configmap,
        data,
        f"{name}-{job_spec_digest8({'spec': spec})}",
        spec,
        annotations,
    )


def verify_job(ctx: Context, deployment_digest8: str) -> list[Manifest]:
    """The verify Job, which proves the library loaded and Maintainerr's reads still answer.

    DECIDED: Maintainerr's read contract is checked here, not in a maintainerr verify Job.
    This Job already re-runs on every sonarr bump and holds sonarr's key; a maintainerr Job
    would run only when Maintainerr rolls. A failure holds the revision, because the revision
    changes sonarr.
    """
    script = "sonarr_verify.py"
    return digest_job(
        ctx,
        "sonarr-verify",
        script,
        role_file(ctx, f"files/{script}", rstrip=False),
        # No retry: a flaky check fails rather than passing on a second try.
        {"backoffLimit": 0, "activeDeadlineSeconds": 300},
        [
            *_api_env(ctx),
            {"name": "SONARR_DEPLOYMENT_DIGEST8", "value": deployment_digest8},
        ],
        verify_legs=True,
    )


def release_profile_job(ctx: Context, deployment_digest8: str) -> list[Manifest]:
    """The seed Job that declares the air-date Release Profile and its Auto Tagging rules.

    `files/seed_sonarr_release_profile.py` has the rule and why anime is excluded. The Job
    changes nothing when the profile already matches.

    DECIDED: this Job owns the profile, not configarr. configarr 1.39.2 refuses a negative
    `air_date_grace_period`, and the rule needs one. configarr's config has no
    `release_profiles` block, so it never touches Sonarr's release profiles; adding that
    block would delete this one.
    """
    script = "seed_sonarr_release_profile.py"
    declaration = {
        "name": ctx["sonarr_k8s_air_date_profile_name"],
        "air_date_grace_hours": int(ctx["sonarr_k8s_air_date_grace_hours"]),
        "excluded_tags": ctx["sonarr_k8s_air_date_excluded_tags"],
        "excluded_series_types": ctx["sonarr_k8s_air_date_excluded_series_types"],
    }
    return digest_job(
        ctx,
        "sonarr-release-profile",
        script,
        role_file(ctx, f"files/{script}", rstrip=False),
        # One retry: a second run reads the profile again and writes only what still
        # differs. The deadline covers seven API calls of 30s and the helper's 60s of
        # connect retries, under the 600s every `<tag>-verify` Kustomization waits.
        {"backoffLimit": 1, "activeDeadlineSeconds": 300},
        [
            *_api_env(ctx),
            {
                "name": "SONARR_RELEASE_PROFILE",
                "value": json.dumps(declaration, sort_keys=True),
            },
            {"name": "SONARR_DEPLOYMENT_DIGEST8", "value": deployment_digest8},
        ],
        sa=VERIFY_SA,
        container="seed",
        annotations={
            "homelab/job-kind": "mutation",
            "homelab/rerun-safe": "k8s/roles/sonarr/tests/test_seed_sonarr_release_profile.py"
            "::test_a_second_run_changes_nothing",
        },
    )
