"""prowlarr's manifests, flaresolverr beside it, and the Jobs Flux runs in `prowlarr-verify`."""

from renderer.builders import edge, servarr, workload
from renderer.builders.payload import repo_file, role_file
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest8 import digest8
from renderer.renderer_lib.digest_job import digest_job, verify_sa
from renderer.template_filters.homepage_tiles import netpol_callers

FLARESOLVERR = "flaresolverr"
RUN = "prowlarr-run"
TMP = "prowlarr-tmp"
FS_APP = "flaresolverr-app"
FS_TMP = "flaresolverr-tmp"
SYNCED_APPS = ("sonarr", "radarr", "lidarr")

# The budget of both Deployments, sized from a cold pull: daniel-server pulls the 292 MB
# flaresolverr digest in 8m53.87s and prowlarr's own 80 MB image in 3m40.96s, both uncached.
# The flaresolverr pod starts 535s after it is scheduled.
# DECIDED: 780s, which leaves 245s over the one measured pull. A cached image rolls in seconds,
# so the budget costs time only on a real hang.
ROLLOUT_TIMEOUT = "780s"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    entry = ctx["container_item"]
    fs_port = ctx["prowlarr_k8s_flaresolverr_port"]
    return {
        "app-keys-cronjob.yaml": app_keys(ctx),
        "deployment.yaml": [deployment(ctx)],
        "deployment-flaresolverr.yaml": [flaresolverr(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        # Host traffic to the VIP arrives from cni0 on traefik's node or flannel.1 from the
        # other. The bridge's address never arrives here; only postflight reads this route.
        "ingressroute-monitoring.yaml": [
            edge.monitoring_route(
                ctx,
                "/api/v1/indexer",
                [*ctx["k3s_cni0_gateways"], *ctx["k3s_flannel_node_ips"]],
                include_bridge_ip=False,
            )
        ],
        "networkpolicy-flaresolverr.yaml": [flaresolverr_fence(ctx)],
        # Keep traefik, which covers a pod lacking the baseline label, and prowlarr-verify,
        # the verify Job's control leg. prowlarr-verify must never join flaresolverr's fence.
        "networkpolicy-prowlarr.yaml": [
            edge.networkpolicy(ctx, entry["name"], entry["port"], netpol_callers(entry))
        ],
        "service.yaml": [edge.default_service(ctx)],
        # The name is load-bearing: prowlarr's seeded database stores http://flaresolverr:8191.
        "service-flaresolverr.yaml": [edge.service(ctx, FLARESOLVERR, fs_port)],
    }


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """The Jobs of `prowlarr-verify`, which Flux applies once `prowlarr` is Ready."""
    return {
        "job.yaml": verify_job(ctx),
        "notification.yaml": notification(ctx, digest8([deployment(ctx)])),
        # No Role: the Jobs dial prowlarr and flaresolverr over the pod network and exec into
        # no pod.
        "rbac.yaml": [verify_sa(ctx, "prowlarr-verify")],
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


def verify_job(ctx: Context) -> list[Manifest]:
    """The Job that proves flaresolverr's fence refuses a pod it does not list.

    The pod is `app: prowlarr-verify`. It dials prowlarr as the control, which prowlarr's
    `netpol_from` admits, and flaresolverr, whose fence must refuse it.
    k8s/roles/prowlarr/tests/test_prowlarr_verify.py fails if that fence admits the label.

    DECIDED: the spec embeds a digest of flaresolverr's NetworkPolicy and Deployment, not
    prowlarr's Deployment as sonarr's embeds its app's. The fence is what this Job tests, so
    an edit to it alone must rename the Job. The Deployment is in the digest because a roll
    replaces the pod the policy selects.
    """
    entry = ctx["container_item"]
    namespace = ctx["k8s_namespace"]
    script = "prowlarr_verify.py"
    fs_port = ctx["prowlarr_k8s_flaresolverr_port"]
    return digest_job(
        ctx,
        "prowlarr-verify",
        script,
        role_file(ctx, f"files/{script}", rstrip=False),
        # A flaky check fails rather than passing on a retry.
        {"backoffLimit": 0, "activeDeadlineSeconds": 180},
        [
            {
                "name": "CONTROL_URL",
                "value": f"http://{entry['name']}.{namespace}.svc.cluster.local:{entry['port']}/",
            },
            {
                "name": "FLARESOLVERR_URL",
                "value": f"http://{FLARESOLVERR}.{namespace}.svc.cluster.local:{fs_port}/",
            },
            {
                "name": "PROWLARR_RENDER_DIGEST8",
                "value": digest8([flaresolverr_fence(ctx), flaresolverr(ctx)]),
            },
        ],
        verify_legs=True,
    )


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    ping = {"path": "/ping", "port": port, "httpHeaders": servarr.PROBE_HOST_HEADER}
    container = {
        "name": "prowlarr",
        "image": ctx["prowlarr_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        # The s6 privilege-drop set.
        #
        # Read-only root: the LSIO init detects it and skips the PUID/PGID usermod, so abc keeps
        # the image's uid 911 and the init re-owns /config to it.
        "securityContext": workload.hardened_security_context(
            add=["CHOWN", "SETUID", "SETGID", "FOWNER", "DAC_OVERRIDE"],
        ),
        "env": [
            # Kept for TZ; on a read-only root the init ignores PUID and PGID.
            *workload.lsio_env(ctx),
            {"name": "S6_READ_ONLY_ROOT", "value": "1"},
            # The image points TMPDIR at /run/prowlarr-temp, on the memory-backed /run. The
            # scheduled backup copies the whole database there before zipping it.
            {"name": "TMPDIR", "value": "/tmp"},
            {"name": "PROWLARR__LOG__LEVEL", "value": ctx["prowlarr_k8s_log_level"]},
            {"name": "PROWLARR__LOG__ROTATE", "value": ctx["prowlarr_k8s_log_rotate"]},
            # Usage analytics to servarr.com, which are on by default.
            {"name": "PROWLARR__LOG__ANALYTICSENABLED", "value": "false"},
            # Pinned to the values the UI holds, so a reset config.xml cannot open the app.
            {"name": "PROWLARR__AUTH__METHOD", "value": "Forms"},
            {"name": "PROWLARR__AUTH__REQUIRED", "value": "DisabledForLocalAddresses"},
            servarr.allowed_hosts_env(ctx),
        ],
        "volumeMounts": [
            {"name": "prowlarr-config", "mountPath": "/config"},
            {"name": RUN, "mountPath": "/run"},
            {"name": TMP, "mountPath": "/tmp"},
        ],
        "readinessProbe": {
            "httpGet": ping,
            "initialDelaySeconds": 15,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": ping,
            "initialDelaySeconds": 60,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["prowlarr_k8s_cpu_limit"],
            mem_limit=ctx["prowlarr_k8s_mem_limit"],
            cpu_request=ctx["prowlarr_k8s_cpu_request"],
            mem_request=ctx["prowlarr_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "prowlarr", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # The config claim is ReadWriteOnce, so a rolling update deadlocks: the new pod
            # waits for a volume the old pod has not released.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "progressDeadlineSeconds": _seconds(ROLLOUT_TIMEOUT),
            "selector": {"matchLabels": {"app": "prowlarr"}},
            "template": {
                "metadata": {
                    "labels": {"app": "prowlarr", "netpol-baseline": "enforced"}
                },
                "spec": {
                    # No fsGroup: the image chowns /config itself. No media mount: prowlarr
                    # never reads library files, so it gets no write access to them.
                    **workload.pod_shell("homelab-standard"),
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [
                        container,
                        servarr.exportarr(
                            ctx, "prowlarr", ctx["prowlarr_k8s_exportarr_image"]
                        ),
                    ],
                    "volumes": [
                        {
                            "name": "prowlarr-config",
                            "persistentVolumeClaim": {
                                "claimName": ctx["prowlarr_k8s_claim"]
                            },
                        },
                        # Memory because s6 expects a tmpfs at /run; it counts against the
                        # memory limit. kubelet makes it root-owned, which keeps the LSIO init
                        # out of its non-root mode.
                        {
                            "name": RUN,
                            "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"},
                        },
                        {"name": TMP, "emptyDir": {}},
                    ],
                },
            },
        },
    }


def flaresolverr(ctx: Context) -> Manifest:
    """flaresolverr, a Deployment of its own and not a sidecar.

    A headless browser rendering hostile pages must not share prowlarr's network namespace
    and lifecycle; the NetworkPolicy beside it does the isolation.
    """
    port = ctx["prowlarr_k8s_flaresolverr_port"]
    probe = {"path": "/", "port": port}
    container = {
        "name": FLARESOLVERR,
        "image": ctx["prowlarr_k8s_flaresolverr_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        # No capability back: the image does not chown its config at start, so it has no
        # root phase. The uid is pinned because it renders untrusted pages.
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=1000
        ),
        "env": [
            # At info the log is mostly readiness probes; a solve failure logs at ERROR.
            # monitor-bridge's prowlarr_indexers check, not this log, reports a failing
            # challenge.
            {"name": "LOG_LEVEL", "value": "warning"},
            {
                "name": "DISABLE_MEDIA",
                "value": str(bool(ctx["prowlarr_k8s_fs_disable_media"])).lower(),
            },
            {"name": "TZ", "value": ctx["tz"]},
        ],
        "volumeMounts": [
            {"name": "flaresolverr-config", "mountPath": "/config"},
            {"name": FS_APP, "mountPath": "/app"},
            {"name": FS_TMP, "mountPath": "/tmp"},
        ],
        "readinessProbe": {
            "httpGet": probe,
            "initialDelaySeconds": 10,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": probe,
            "initialDelaySeconds": 60,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["prowlarr_k8s_fs_cpu_limit"],
            mem_limit=ctx["prowlarr_k8s_fs_mem_limit"],
            cpu_request=ctx["prowlarr_k8s_fs_cpu_request"],
            mem_request=ctx["prowlarr_k8s_fs_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": FLARESOLVERR, "namespace": ctx["k8s_namespace"]},
        "spec": {
            # A surge runs two pods behind one Service mid-rollout. Prowlarr's sessionless
            # request.get and request.post calls leave no per-pod state, so that is
            # inferred safe; upstream's docs do not say.
            **workload.spec_shell("RollingUpdate", max_surge=1, max_unavailable=0),
            "replicas": 1,
            # A cold pull of this image takes 8m54s, inside prowlarr's rollout budget.
            "progressDeadlineSeconds": _seconds(ROLLOUT_TIMEOUT),
            "selector": {"matchLabels": {"app": FLARESOLVERR}},
            "template": {
                "metadata": {
                    "labels": {
                        "app": FLARESOLVERR,
                        # The baseline is additive and would admit traefik, prometheus and
                        # the node CIDRs beside the fence that admits only prowlarr.
                        "netpol-baseline-exempt": "true",
                    }
                },
                "spec": {
                    **workload.pod_shell("homelab-standard"),
                    **workload.node_affinity_preference("daniel-server"),
                    # undetected_chromedriver patches /app/chromedriver in place, and HOME is
                    # /app, so the app tree is a seeded emptyDir.
                    "initContainers": [
                        workload.seed_from_image_init(
                            ctx,
                            "seed-app",
                            ctx["prowlarr_k8s_flaresolverr_image"],
                            {FS_APP: "/app"},
                        )
                    ],
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "flaresolverr-config",
                            "emptyDir": {"sizeLimit": "1Gi"},
                        },
                        # Chrome's cache and config under HOME.
                        {"name": FS_APP, "emptyDir": {"sizeLimit": "1Gi"}},
                        # The cap on the Chrome profile, which undetected_chromedriver makes
                        # with mkdtemp, and Xvfb's socket: runaway growth would put the node
                        # under ephemeral-storage pressure and evict other pods.
                        {"name": FS_TMP, "emptyDir": {"sizeLimit": "1Gi"}},
                    ],
                },
            },
        },
    }


def flaresolverr_fence(ctx: Context) -> Manifest:
    """flaresolverr's caller fence, which admits prowlarr alone."""
    return edge.networkpolicy(
        ctx, FLARESOLVERR, ctx["prowlarr_k8s_flaresolverr_port"], ["prowlarr"]
    )


def app_keys(ctx: Context) -> list[Manifest]:
    """The CronJob that writes the SOPS app API keys into Prowlarr's application entries.

    `files/seed_prowlarr_app_keys.py` has the design.

    DECIDED: the seed runs on a schedule as well as once per revision. A `prowlarr-config`
    revert restores whatever key the snapshot held and changes no render, so only a
    scheduled run writes the SOPS key back. A second run writes nothing, so the schedule
    costs one list call and three app tests an hour. `flux_cronjob_gates` copies the
    jobTemplate into `prowlarr-verify`, which waits on sonarr, radarr and lidarr
    (`flux_verify_after`), so a revision still seeds the keys before it passes.

    DECIDED: the keys come from the `<app>-exportarr` Secrets, which each app's own render
    applies. A Secret of its own here would be a second copy of each key to keep in step.

    DECIDED: the jobTemplate embeds the `cluster-vars.source` digest of the three app keys.
    Their Secrets render in the apps' own directories, so a rotation moves nothing in
    `cluster/prowlarr/`; the digest renames the gate Job, and the seed runs again.

    The pod carries `app: prowlarr-verify`, a peer prowlarr's `netpol_from` admits, and it
    dials only prowlarr. Prowlarr dials the apps itself.
    """
    entry = ctx["container_item"]
    namespace = ctx["k8s_namespace"]
    script = "seed_prowlarr_app_keys.py"
    configmap = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "prowlarr-app-keys", "namespace": namespace},
        "data": {
            script: role_file(ctx, f"files/{script}") + "\n",
            "flux_job_connect.py": repo_file(
                ctx, "scripts/renderer/job_files/flux_job_connect.py"
            )
            + "\n",
        },
    }
    container = {
        "name": "seed",
        "image": ctx["prowlarr_k8s_app_keys_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", f"/seed/{script}"],
        "env": [
            {
                "name": "PROWLARR_URL",
                "value": f"http://{entry['name']}.{namespace}.svc.cluster.local:{entry['port']}",
            },
            workload.secret_env(
                "PROWLARR_API_KEY", f"{entry['name']}-exportarr", "api_key"
            ),
            *(
                workload.secret_env(
                    f"{app.upper()}_API_KEY", f"{app}-exportarr", "api_key"
                )
                for app in SYNCED_APPS
            ),
            {
                "name": "APP_KEYS_DIGEST8",
                "value": servarr.key_digest8(
                    ctx, [f"{app}_api_key" for app in SYNCED_APPS]
                ),
            },
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
        ],
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=65534, run_as_group=65534
        ),
        "volumeMounts": [
            {"name": "prowlarr-app-keys", "mountPath": "/seed", "readOnly": True}
        ],
        "resources": workload.container_resources(
            cpu_limit="100m", mem_limit="64Mi", cpu_request="10m", mem_request="32Mi"
        ),
    }
    cronjob = {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {"name": "prowlarr-app-keys", "namespace": namespace},
        "spec": {
            "schedule": ctx["prowlarr_k8s_app_keys_schedule"],
            "timeZone": "Etc/UTC",
            # The gate Job runs outside this policy. Two runs at once each PUT the same key.
            "concurrencyPolicy": "Forbid",
            "startingDeadlineSeconds": 600,
            "successfulJobsHistoryLimit": 1,
            "failedJobsHistoryLimit": 2,
            "jobTemplate": {
                "spec": {
                    # Under the 600s every verify Kustomization waits.
                    "activeDeadlineSeconds": 300,
                    "ttlSecondsAfterFinished": ctx[
                        "prowlarr_k8s_app_keys_job_ttl_seconds"
                    ],
                    # A rerun tests each entry again and writes only a key Prowlarr still
                    # rejects.
                    "backoffLimit": 1,
                    "template": {
                        "metadata": {
                            "labels": {
                                "app": "prowlarr-verify",
                                "netpol-baseline": "enforced",
                            }
                        },
                        "spec": {
                            "restartPolicy": "Never",
                            "enableServiceLinks": False,
                            # The seed reads Prowlarr's API, not the Kubernetes API.
                            "automountServiceAccountToken": False,
                            "priorityClassName": "homelab-best-effort",
                            "containers": [container],
                            "volumes": [
                                {
                                    "name": "prowlarr-app-keys",
                                    "configMap": {"name": "prowlarr-app-keys"},
                                }
                            ],
                        },
                    },
                }
            },
        },
    }
    return [configmap, cronjob]


def _seconds(timeout: str) -> int:
    return int(timeout.removesuffix("s"))
