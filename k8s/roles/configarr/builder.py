"""configarr's manifests: the nightly sync CronJob and the config Secret it reads."""

from renderer.builders import workload
from renderer.builders.payload import opaque_secret, payload
from renderer.builders.role import Context, Manifest


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "config-secret.yaml": [config_secret(ctx)],
        "cronjob.yaml": [cronjob(ctx)],
    }


def config_secret(ctx: Context) -> Manifest:
    """The sync config, a Secret because it embeds both *arr API keys.

    It is rendered from `templates/config/config.yml.j2`, not copied, so two grab policies
    cannot drift.
    """
    return opaque_secret(
        ctx, "configarr-config", {"config.yml": payload(ctx, "config/config.yml.j2")}
    )


def cronjob(ctx: Context) -> Manifest:
    container = {
        "name": "configarr",
        "image": ctx["configarr_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        # A failed instance ends the run non-zero, so the Job runs the sync again. Without it
        # configarr logs the error and exits 0.
        "env": [{"name": "STOP_ON_ERROR", "value": "true"}],
        # configarr writes its guide clones to /app/repos; /tmp is the one other path Node
        # or git may touch.
        "securityContext": workload.hardened_security_context(),
        "volumeMounts": [
            {"name": "configarr-tmp", "mountPath": "/tmp"},
            # configarr never writes here: the directory holds one file, config.yml.
            {
                "name": "configarr-config",
                "mountPath": "/app/config",
                "readOnly": True,
            },
            {"name": "configarr-repos", "mountPath": "/app/repos"},
        ],
        "resources": workload.container_resources(
            cpu_limit=ctx["configarr_k8s_cpu_limit"],
            mem_limit=ctx["configarr_k8s_mem_limit"],
            cpu_request=ctx["configarr_k8s_cpu_request"],
            mem_request=ctx["configarr_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {"name": "configarr", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "schedule": ctx["configarr_k8s_schedule"],
            # Without this the schedule is UTC, which is not what "30 4" meant on
            # daniel-server.
            "timeZone": ctx["tz"],
            # Forbid, not Replace: a still-running sync holds custom-format state mid-write,
            # and a second would race the API.
            "concurrencyPolicy": "Forbid",
            # A missed schedule is not made up; ConfigarrSyncStale notices.
            "startingDeadlineSeconds": 600,
            "successfulJobsHistoryLimit": ctx["configarr_k8s_successful_history"],
            "failedJobsHistoryLimit": ctx["configarr_k8s_failed_history"],
            "jobTemplate": {
                # On the Job, not just the pod, so the Flux gate Job copies it: sonarr's and
                # radarr's fences admit `app: configarr`.
                "metadata": {"labels": {"app": "configarr"}},
                "spec": {
                    "activeDeadlineSeconds": ctx["configarr_k8s_timeout"],
                    "ttlSecondsAfterFinished": ctx["configarr_k8s_job_ttl_seconds"],
                    # One more sync after a failed one, so an *arr that was restarting pages
                    # nobody. ConfigarrSyncFailed fires when the second fails too.
                    "backoffLimit": 1,
                    "template": {
                        "metadata": {
                            "labels": {
                                "app": "configarr",
                                "netpol-baseline": "enforced",
                            }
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
                                    "name": "configarr-config",
                                    "secret": {"secretName": "configarr-config"},
                                },
                                # An emptyDir, not a PVC: a cache of two public git repos,
                                # re-cloned in seconds.
                                {"name": "configarr-repos", "emptyDir": {}},
                                {"name": "configarr-tmp", "emptyDir": {}},
                            ],
                        },
                    },
                },
            },
        },
    }
