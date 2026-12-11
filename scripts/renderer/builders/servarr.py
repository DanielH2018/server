"""The shapes the *arr library managers share: their Deployment and their notification seed.

`k8s/templates/arr-deployment.yml.j2`, `exportarr.yml.j2`,
`arr-allowed-hosts.yml.j2` and `arr-notification-seed.yml.j2` hold the same shapes for the
roles that still render templates.
`scripts/renderer/tests/builder/test_builder_job_shapes_match_templates.py` holds each function
to its template.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

from lib import yaml_fast
from lib.json_types import as_object
from lib.role_files import cluster_vars_source_path
from renderer.builders import workload
from renderer.builders.role import Context, Manifest

METRICS_PORT = 9707
WEBHOOK_KEY = "arr_discord_webhook_url"


def deployment(
    ctx: Context,
    app: str,
    *,
    image: str,
    exportarr_image: str,
    rollout_timeout: str,
    log_level: str,
    log_rotate: str,
    docker_mods: str,
    config_claim: str,
    media_claim: str,
    cpu_limit: object,
    mem_limit: object,
    cpu_request: object,
    mem_request: object,
    additional_metrics: bool = False,
    allowed_hosts_extra: Sequence[str] | None = None,
) -> Manifest:
    """The Deployment of one library manager: the app, its exportarr sidecar and two claims.

    The config claim mounts at `/config` and the shared media tree at `/data`. The app's
    database stores absolute in-container paths, so a media tree mounted anywhere else still
    loads the library and fails every import.

    Args:
        ctx: The role's render context. The port is its entry's.
        app: `sonarr`, `radarr` or `lidarr`. The object's name, both labels, the container,
            the config volume, the `<APP>__*` env keys and the exportarr subcommand derive
            from it.
        image: The app's pin, from the role's own defaults, where Renovate reads it.
        exportarr_image: The sidecar's pin, from the role's own defaults too.
        rollout_timeout: The role's rollout budget, such as `660s`. It becomes
            `progressDeadlineSeconds`, so the deadline moves with Flux's wait.
        log_level: The app's log level. Upstream's default is debug.
        log_rotate: How many log files the app keeps. Upstream's default is 50.
        docker_mods: The LinuxServer mods the image installs at start.
        config_claim: The claim that holds the app's database.
        media_claim: The shared media claim.
        cpu_limit: The app container's CPU limit.
        mem_limit: The app container's memory limit.
        cpu_request: The app container's CPU request.
        mem_request: The app container's memory request.
        additional_metrics: Turn on the sidecar's slow collectors (`exportarr`).
        allowed_hosts_extra: Turn on the app's Allowed Hosts list, with these addresses
            beyond the names `allowed_hosts` derives. The probes then send
            `Host: localhost`. None leaves the app accepting any Host.
    """
    port = ctx["container_item"]["port"]
    prefix = app.upper()
    ping: Manifest = {"path": "/ping", "port": port}
    hosts_env = []
    if allowed_hosts_extra is not None:
        hosts_env = [
            {
                "name": f"{prefix}__SERVER__ALLOWEDHOSTS",
                "value": ",".join(
                    f"{host}" for host in allowed_hosts(ctx, allowed_hosts_extra)
                ),
            }
        ]
        # The kubelet sends the pod IP as Host, which Allowed Hosts rejects.
        ping["httpHeaders"] = [{"name": "Host", "value": "localhost"}]
    container = {
        "name": app,
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        # The s6 privilege-drop set.
        "securityContext": workload.hardened_security_context(
            writable_root="not tried read-only",
            add=["CHOWN", "SETUID", "SETGID", "FOWNER", "DAC_OVERRIDE"],
        ),
        "env": [
            *workload.lsio_env(ctx),
            {"name": f"{prefix}__LOG__LEVEL", "value": log_level},
            {"name": f"{prefix}__LOG__ROTATE", "value": log_rotate},
            # Usage analytics to servarr.com, which are on by default.
            {"name": f"{prefix}__LOG__ANALYTICSENABLED", "value": "false"},
            # Pinned to the values the UI holds, so a reset config.xml cannot open the app.
            {"name": f"{prefix}__AUTH__METHOD", "value": "Forms"},
            {"name": f"{prefix}__AUTH__REQUIRED", "value": "DisabledForLocalAddresses"},
            {"name": "DOCKER_MODS", "value": docker_mods},
            *hosts_env,
        ],
        "volumeMounts": [
            {"name": f"{app}-config", "mountPath": "/config"},
            {"name": "media", "mountPath": "/data"},
        ],
        # The mods install before the app serves /ping, and their payload is set upstream.
        # Ten minutes for a first boot, and liveness starts only once this has passed.
        "startupProbe": {"httpGet": ping, "periodSeconds": 10, "failureThreshold": 60},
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
            cpu_limit=cpu_limit,
            mem_limit=mem_limit,
            cpu_request=cpu_request,
            mem_request=mem_request,
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": app, "namespace": ctx["k8s_namespace"]},
        "spec": {
            # The config claim is ReadWriteOnce, so a rolling update deadlocks: the new pod
            # waits for a volume the old pod has not released.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "progressDeadlineSeconds": int(rollout_timeout.removesuffix("s")),
            "selector": {"matchLabels": {"app": app}},
            "template": {
                "metadata": {"labels": {"app": app, "netpol-baseline": "enforced"}},
                "spec": {
                    # No fsGroup: the image chowns /config itself, and an fsGroup would make
                    # the kubelet chown the whole media volume on every mount.
                    **workload.pod_shell("homelab-standard"),
                    "containers": [
                        container,
                        exportarr(ctx, app, exportarr_image, additional_metrics),
                    ],
                    "volumes": [
                        {
                            "name": f"{app}-config",
                            "persistentVolumeClaim": {"claimName": config_claim},
                        },
                        {
                            "name": "media",
                            "persistentVolumeClaim": {"claimName": media_claim},
                        },
                    ],
                },
            },
        },
    }


def allowed_hosts(ctx: Context, extra: Sequence[str]) -> list[str]:
    """Every Host header the role's app is reached by: its Service's names, its routes, then `extra`.

    With the list set, the app answers 400 to any other Host, except `localhost` and the
    pod's own hostname, and logs it only at debug level. So a caller by IP needs its address
    in `extra`. The port is not part of a match.
    """
    entry, namespace, domain = (
        ctx["container_item"],
        ctx["k8s_namespace"],
        ctx["domain"],
    )
    app = entry["name"]
    host = entry.get("hostname", app)
    public = ctx["k8s_public_route"] and entry.get("public_route", True)
    return [
        app,
        f"{app}.{namespace}",
        f"{app}.{namespace}.svc",
        f"{app}.{namespace}.svc.cluster.local",
        f"{host}.local.{domain}",
        *([f"{host}.{domain}"] if public else []),
        *extra,
    ]


def exportarr(
    ctx: Context, app: str, image: str, additional_metrics: bool = False
) -> Manifest:
    """The exportarr metrics sidecar of `app`, which reads the app over `localhost`.

    It shares the pod's network namespace, so it needs no entry in the app's caller fence,
    and the baseline admits Prometheus to its port. It has no readiness probe on purpose: a
    sidecar that is not ready takes the whole pod out of its Service, so an exporter outage
    would become an application outage.

    Args:
        ctx: The role's render context. The app's port is its entry's.
        app: The exportarr subcommand, which selects the API dialect.
        image: The pin, from the role's own defaults, where Renovate reads it.
        additional_metrics: Pass `--enable-additional-metrics`. Only sonarr's episode
            collector sits behind it, at two more API calls per series per scrape.
    """
    return {
        "name": "exportarr",
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "args": [app, *(["--enable-additional-metrics"] if additional_metrics else [])],
        "ports": [{"name": "metrics", "containerPort": METRICS_PORT}],
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=int(ctx["puid"]), run_as_group=int(ctx["pgid"])
        ),
        "env": [
            {"name": "PORT", "value": str(METRICS_PORT)},
            {
                "name": "URL",
                "value": f"http://localhost:{ctx['container_item']['port']}",
            },
            workload.secret_env("APIKEY", f"{app}-exportarr", "api_key"),
            {"name": "TZ", "value": ctx["tz"]},
            # At info it logs one line per API request of every scrape.
            {"name": "LOG_LEVEL", "value": "warn"},
        ],
        "livenessProbe": {
            "httpGet": {"path": "/healthz", "port": METRICS_PORT},
            "initialDelaySeconds": 30,
            "periodSeconds": 30,
        },
        "resources": {
            "requests": {"cpu": "5m", "memory": "24Mi"},
            # The sidecar does all its work in one burst per scrape, so the CPU limit is
            # sized against the CFS quota per period: `exportarr.yml.j2` has the numbers.
            "limits": {"cpu": "500m", "memory": "64Mi"},
        },
    }


class SeedJob(NamedTuple):
    """The arguments of `renderer.renderer_lib.digest_job.digest_job` for arr-notification's seed."""

    name: str
    script: str
    script_text: str
    head: Mapping[str, int]
    env: Sequence[Manifest]
    sa: str
    container: str
    annotations: Mapping[str, str]


def notification_secret(ctx: Context) -> Manifest:
    """The Secret `<app>-notification`, which carries the webhook URL the seed Job reads."""
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": f"{ctx['container_item']['name']}-notification",
            "namespace": ctx["k8s_namespace"],
        },
        "type": "Opaque",
        "stringData": {"webhook_url": ctx[WEBHOOK_KEY]},
    }


def notification_seed(
    ctx: Context, defaults_text: str, script_text: str, deployment_digest8: str
) -> SeedJob:
    """The arguments of arr-notification's seed Job for the entry's app.

    The Job declares the app's Discord notification after each revision that rolls the app.
    It runs as `<app>-verify` and carries that label, so the one `<app>-verify` peer in the
    app's `netpol_from` admits it. The API key comes from `<app>-exportarr`, which the app's
    own render applies. `<app>-notification`, which `notification_secret` writes, carries the
    webhook.

    The role hands them to `digest_job`, which hashes them into the Job's name. A library
    function that hashed them would be a library shape, which the secret-use check trusts
    with any argument.

    The caller reads arr-notification's two files, so that the role's own builder holds its
    edge to that role, where `lib.k8s_lookups` reads it.

    Args:
        ctx: The render context of the role's `verify(ctx)`.
        defaults_text: The text of arr-notification's `defaults/main.yml`.
        script_text: The text of arr-notification's `files/seed_arr_notification.py`,
            with its trailing whitespace stripped, as `arr-notification-seed.yml.j2`'s
            callers read it. The ConfigMap's name hashes the text.
        deployment_digest8: `renderer_lib.digest8.digest8` of the app's Deployment, which renames the Job
            whenever the Deployment changes.

    Raises:
        ValueError: `cluster-vars.source` holds no line for the webhook key.
    """
    app = ctx["container_item"]["name"]
    defaults = as_object(
        yaml_fast.safe_load(defaults_text), "arr-notification defaults"
    )
    # A digest of the key's ciphertext, so a rotation of the webhook alone renames the Job
    # and the seed writes the new URL. The Secret's own text does not move on a rotation.
    source = cluster_vars_source_path(Path(ctx["role_path"])).read_text()
    webhook = next(
        (line for line in source.splitlines() if line.split()[:1] == [WEBHOOK_KEY]),
        None,
    )
    if webhook is None:
        raise ValueError(f"cluster-vars.source holds no {WEBHOOK_KEY}")
    env = [
        {"name": "ARR_APP", "value": app},
        # The Service by its cluster name. The script appends the app's port.
        {
            "name": "ARR_HOST",
            "value": f"{app}.{ctx['k8s_namespace']}.svc.cluster.local",
        },
        workload.secret_env("ARR_API_KEY", f"{app}-exportarr", "api_key"),
        workload.secret_env(
            "ARR_DISCORD_WEBHOOK_URL", f"{app}-notification", "webhook_url"
        ),
        {"name": "ARR_NOTIFICATION_NAME", "value": defaults["arr_notification_name"]},
        {"name": "ARR_NOTIFICATION_USERNAME", "value": app.capitalize()},
        {
            "name": "ARR_NOTIFICATION_TRIGGERS",
            "value": json.dumps(defaults["arr_notification_triggers"]),
        },
        {
            "name": "ARR_NOTIFICATION_INCLUDE_HEALTH_WARNINGS",
            "value": str(defaults["arr_notification_include_health_warnings"]).lower(),
        },
        {"name": "ARR_DEPLOYMENT_DIGEST8", "value": deployment_digest8},
        {
            "name": "ARR_WEBHOOK_DIGEST8",
            "value": hashlib.sha256(webhook.encode()).hexdigest()[:8],
        },
    ]
    return SeedJob(
        name=f"{app}-notification-seed",
        script="seed_arr_notification.py",
        script_text=script_text,
        # One retry: the seed adopts and never deletes, so a second run writes only what is
        # still missing. The deadline stays under the 600s every `<tag>-verify`
        # Kustomization waits.
        head={"backoffLimit": 1, "activeDeadlineSeconds": 300},
        env=env,
        sa=f"{app}-verify",
        container="seed",
        annotations={
            "homelab/job-kind": "mutation",
            "homelab/rerun-safe": "k8s/roles/arr-notification/tests/test_seed_job.py"
            "::test_a_second_run_changes_nothing",
        },
    )
