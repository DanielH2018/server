"""bazarr's manifests: the Deployment, its caller fence, and the daily providers check."""

from renderer.builders import edge, servarr, workload
from renderer.builders.payload import opaque_secret, role_file
from renderer.builders.role import Context, Manifest
from renderer.template_filters.homepage_tiles import netpol_callers

CHECK = "bazarr-providers-check"
RUN = "bazarr-run"
TMP = "bazarr-tmp"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    entry = ctx["container_item"]
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        # baseline-ingress admits only traefik, prometheus and the two cni0 gateways, so
        # monitor-bridge needs this fence. Its callers are the entry's `netpol_from`, which
        # lists traefik too, so the fence states its whole caller set.
        "networkpolicy-bazarr.yaml": [
            edge.networkpolicy(ctx, entry["name"], entry["port"], netpol_callers(entry))
        ],
        "providers-check-configmap.yaml": [providers_check_configmap(ctx)],
        "providers-check-cronjob.yaml": [providers_check_cronjob(ctx)],
        "providers-check-secret.yaml": [providers_check_secret(ctx)],
        "service.yaml": [edge.default_service(ctx)],
    }


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    ping = {"path": "/ping", "port": port, "httpHeaders": servarr.PROBE_HOST_HEADER}
    container = {
        "name": "bazarr",
        "image": ctx["bazarr_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        # The s6 privilege-drop set; no NET_BIND_SERVICE, since the port is above 1024.
        #
        # Read-only root: the init skips its PUID/PGID usermod, so the image bakes abc's ids
        # from the estate (templates/Dockerfile.j2). The media folders are mode 2755 and owned
        # by the estate uid, so abc must be that uid to write subtitles beside them.
        # DECIDED: a baked uid over LSIO's non-root mode (runAsUser plus a /run chowned to it).
        # Non-root mode would drop these five capabilities, but LSIO does not support it on a
        # read-only root. A read-only root also skips docker mods, so sonarr's and radarr's
        # striptracks needs a built image whichever mode runs it.
        "securityContext": workload.hardened_security_context(
            add=["CHOWN", "SETUID", "SETGID", "FOWNER", "DAC_OVERRIDE"],
        ),
        "env": [
            # Still read: init-bazarr-config re-owns /config to abc on every start.
            *workload.lsio_env(ctx),
            {"name": "S6_READ_ONLY_ROOT", "value": "1"},
        ],
        "volumeMounts": [
            {"name": "bazarr-config", "mountPath": "/config"},
            # /data/media only: bazarr writes subtitles beside the media and never imports.
            {"name": "media", "mountPath": "/data/media", "subPath": "media"},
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
            cpu_limit=ctx["bazarr_k8s_cpu_limit"],
            mem_limit=ctx["bazarr_k8s_mem_limit"],
            cpu_request=ctx["bazarr_k8s_cpu_request"],
            mem_request=ctx["bazarr_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "bazarr", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # The config claim is ReadWriteOnce: a rolling update deadlocks waiting for a
            # volume the old pod has not released.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "bazarr"}},
            "template": {
                "metadata": {
                    "labels": {"app": "bazarr", "netpol-baseline": "enforced"}
                },
                "spec": {
                    # No fsGroup: the LSIO image chowns /config itself, and fsGroup would
                    # chown the whole media volume on every mount.
                    **workload.pod_shell("homelab-standard"),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "bazarr-config",
                            "persistentVolumeClaim": {
                                "claimName": ctx["bazarr_k8s_claim"]
                            },
                        },
                        {
                            "name": "media",
                            "persistentVolumeClaim": {
                                "claimName": ctx["bazarr_k8s_media_claim"]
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


def providers_check_configmap(ctx: Context) -> Manifest:
    """The CronJob's code. The API key reaches the pod from the Secret, never from here."""
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": CHECK, "namespace": ctx["k8s_namespace"]},
        "data": {
            "providers_check.py": role_file(ctx, "files/providers_check.py") + "\n"
        },
    }


def providers_check_secret(ctx: Context) -> Manifest:
    """The API key the check reads as `BAZARR_API_KEY_HEADER`.

    The value is the whole request header, never the bare key. A field whose whole value is
    one secret is a standalone placeholder under Flux, which would add `bazarr_api_key` to
    bazarr's row in the renderer's `standalone_secret_keys.json`.
    """
    return opaque_secret(
        ctx, CHECK, {"api_key_header": f"X-API-KEY: {ctx['bazarr_api_key']}"}
    )


def providers_check_cronjob(ctx: Context) -> Manifest:
    container = {
        "name": CHECK,
        "image": ctx["bazarr_k8s_providers_check_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", "/config/providers_check.py"],
        "env": [
            {
                "name": "BAZARR_URL",
                "value": f"http://bazarr.{ctx['k8s_namespace']}.svc.cluster.local:6767",
            },
            {
                "name": "BAZARR_EXPECTED_PROVIDERS",
                "value": ",".join(ctx["bazarr_k8s_subtitle_providers"]),
            },
            # The ConfigMap mount is read-only, so Python cannot write __pycache__ there.
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
            workload.secret_env("BAZARR_API_KEY_HEADER", CHECK, "api_key_header"),
        ],
        "securityContext": workload.hardened_security_context(),
        "volumeMounts": [
            {
                "name": "bazarr-providers-check-code",
                "mountPath": "/config",
                "readOnly": True,
            }
        ],
        "resources": workload.container_resources(
            cpu_limit=ctx["bazarr_k8s_providers_check_cpu_limit"],
            mem_limit=ctx["bazarr_k8s_providers_check_mem_limit"],
            cpu_request=ctx["bazarr_k8s_providers_check_cpu_request"],
            mem_request=ctx["bazarr_k8s_providers_check_mem_request"],
        ),
    }
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {"name": CHECK, "namespace": ctx["k8s_namespace"]},
        "spec": {
            "schedule": ctx["bazarr_k8s_providers_check_schedule"],
            "timeZone": "Etc/UTC",
            "concurrencyPolicy": "Forbid",
            # A missed day is not made up: the next run reports the same drift.
            "startingDeadlineSeconds": 3600,
            "successfulJobsHistoryLimit": 1,
            "failedJobsHistoryLimit": 2,
            "jobTemplate": {
                "metadata": {"labels": {"app": CHECK}},
                "spec": {
                    "activeDeadlineSeconds": ctx[
                        "bazarr_k8s_providers_check_deadline_seconds"
                    ],
                    "ttlSecondsAfterFinished": ctx[
                        "bazarr_k8s_providers_check_job_ttl_seconds"
                    ],
                    "backoffLimit": 0,
                    "template": {
                        "metadata": {
                            "labels": {"app": CHECK, "netpol-baseline": "enforced"}
                        },
                        "spec": {
                            "restartPolicy": "Never",
                            "enableServiceLinks": False,
                            "automountServiceAccountToken": False,
                            "securityContext": {
                                "runAsUser": ctx["puid"],
                                "runAsGroup": ctx["pgid"],
                                "runAsNonRoot": True,
                            },
                            "priorityClassName": "homelab-best-effort",
                            "containers": [container],
                            "volumes": [
                                {
                                    "name": "bazarr-providers-check-code",
                                    "configMap": {"name": CHECK},
                                }
                            ],
                        },
                    },
                },
            },
        },
    }
