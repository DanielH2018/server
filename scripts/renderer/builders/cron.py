"""The CronJob every role ships, and the pod of one that runs a Python script.

A role hands `cron_job` a schedule, its bounds and a pod. `script_pod` writes the pod of a
script in a ConfigMap, run as nobody on `k8s_python_image`.
"""

from collections.abc import Mapping, Sequence

from renderer.builders import workload
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest_job import (
    NOBODY,
    SERVICE_ACCOUNT_CA,
    script_container,
)


def cron_job(
    name: str,
    namespace: str,
    schedule: str,
    pod: Manifest,
    *,
    deadline: int,
    ttl: int,
    starting_deadline: int,
    labels: Mapping[str, str] | None = None,
    job_labels: bool = True,
    time_zone: str = "Etc/UTC",
    retries: int = 0,
    history: tuple[int, int] = (1, 2),
    annotations: Mapping[str, str] | None = None,
    suspend: bool | None = None,
) -> Manifest:
    """One CronJob that never overlaps itself.

    Args:
        name: The CronJob's name, and its `app` label.
        namespace: Where it runs.
        schedule: The cron expression, read in `time_zone`.
        pod: The pod spec, less the keys this function writes.
        deadline: The Job's `activeDeadlineSeconds`.
        ttl: How long a finished Job stays. Two periods, so the next run replaces it.
        starting_deadline: How late a missed run may still start.
        labels: The pod's labels beside `app`, or in place of it.
        job_labels: Whether the Job carries the `app` label too, so
            `kubectl get jobs -l app=<name>` finds each run and the deploy gate's copy.
        time_zone: The zone of `schedule`.
        retries: The Job's `backoffLimit`. At 0 a failed run waits for the next one.
        history: How many succeeded and failed Jobs are kept.
        annotations: The CronJob's annotations.
        suspend: Its `suspend`. None leaves the key out.
    """
    app = {"app": name}
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {
            "name": name,
            "namespace": namespace,
            **({"annotations": dict(annotations)} if annotations else {}),
        },
        "spec": {
            "schedule": schedule,
            "timeZone": time_zone,
            **({} if suspend is None else {"suspend": suspend}),
            "concurrencyPolicy": "Forbid",
            "startingDeadlineSeconds": starting_deadline,
            "successfulJobsHistoryLimit": history[0],
            "failedJobsHistoryLimit": history[1],
            "jobTemplate": {
                **({"metadata": {"labels": dict(app)}} if job_labels else {}),
                "spec": {
                    "activeDeadlineSeconds": deadline,
                    "ttlSecondsAfterFinished": ttl,
                    "backoffLimit": retries,
                    "template": {
                        "metadata": {"labels": {**app, **(labels or {})}},
                        "spec": {
                            "restartPolicy": "Never",
                            "enableServiceLinks": False,
                            "priorityClassName": "homelab-best-effort",
                            **pod,
                        },
                    },
                },
            },
        },
    }


def script_pod(
    ctx: Context,
    name: str,
    command: str,
    env: Sequence[Manifest],
    configmap: Manifest,
    *,
    cpu_limit: str = "100m",
    mem_limit: str = "64Mi",
    mem_request: str = "32Mi",
) -> Manifest:
    """The pod that runs the script `command` from `configmap` with `name`'s API token.

    Args:
        ctx: The render context.
        name: The container's name and its ServiceAccount's.
        command: The script's path. Its directory is where the ConfigMap mounts.
        env: The container's env entries, before the API server's CA.
        configmap: The volume's `configMap` source.
        cpu_limit: The CPU limit; the request is 10m.
        mem_limit: The memory limit.
        mem_request: The memory request.
    """
    directory, script = command.rsplit("/", 1)
    container = script_container(
        ctx,
        name,
        directory,
        script,
        [*env, {"name": "SSL_CERT_FILE", "value": SERVICE_ACCOUNT_CA}],
        resources=workload.container_resources(
            cpu_limit=cpu_limit,
            mem_limit=mem_limit,
            cpu_request="10m",
            mem_request=mem_request,
        ),
    )
    container["volumeMounts"][0]["name"] = f"{name}-code"
    return {
        "serviceAccountName": name,
        "automountServiceAccountToken": True,
        "securityContext": dict(NOBODY),
        "containers": [container],
        "volumes": [{"name": f"{name}-code", "configMap": configmap}],
    }
