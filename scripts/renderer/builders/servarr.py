"""The shapes the *arr apps share: their Deployment, exportarr sidecar and notification seed.

sonarr, radarr and lidarr call `deployment`. prowlarr writes its own Deployment, because it
mounts no media and prefers a node, and takes the sidecar, the login env and the Allowed Hosts
env from here.
"""

import copy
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
# The kubelet sends the pod IP as Host, which Allowed Hosts rejects.
PROBE_HOST_HEADER = [{"name": "Host", "value": "localhost"}]


def deployment(
    ctx: Context,
    app: str,
    *,
    exportarr_image: str,
    rollout_timeout: str,
    log_level: str,
    log_rotate: str,
    config_claim: str,
    media_claim: str,
    cpu_limit: object,
    mem_limit: object,
    cpu_request: object,
    mem_request: object,
    additional_metrics: bool = False,
    allowed_hosts_extra: Sequence[str] = (),
    api_key_secret: str | None = None,
    mediacover_dest: str | None = None,
    backups_claim: str | None = None,
) -> Manifest:
    """The Deployment of one library manager: the app, its exportarr sidecar and two claims.

    The config claim mounts at `/config` and the shared media tree at `/data`. The app's
    database stores absolute in-container paths, so a media tree mounted anywhere else still
    loads the library and fails every import.

    The root filesystem is read-only, where the LSIO init skips its `PUID` usermod and every
    `DOCKER_MODS` entry. So the pod runs the role's built image, which bakes the estate's
    uid and gid into abc and carries any mod's payload.

    Args:
        ctx: The role's render context. The port is its entry's.
        app: `sonarr`, `radarr` or `lidarr`. The object's name, both labels, the container,
            the config volume, the `<APP>__*` env keys, the exportarr subcommand and
            the built image's name derive from it.
        exportarr_image: The sidecar's pin, from the role's own defaults too.
        rollout_timeout: The role's rollout budget, such as `360s`. It becomes
            `progressDeadlineSeconds`, so the deadline moves with Flux's wait.
        log_level: The app's log level. Upstream's default is debug.
        log_rotate: How many log files the app keeps. Upstream's default is 50.
        config_claim: The claim that holds the app's database.
        media_claim: The shared media claim.
        cpu_limit: The app container's CPU limit.
        mem_limit: The app container's memory limit.
        cpu_request: The app container's CPU request.
        mem_request: The app container's memory request.
        additional_metrics: Turn on the sidecar's slow collectors (`exportarr`).
        allowed_hosts_extra: Addresses the app's Allowed Hosts list admits beyond the names
            `allowed_hosts_env` derives, for a caller that sends one as Host.
        api_key_secret: The Secret whose `api_key` the app adopts as its own API key through
            `<APP>__AUTH__APIKEY`. A fresh app would otherwise mint a key the SOPS copy does
            not match. None leaves the key config.xml holds.
        mediacover_dest: The directory under the media claim's root that holds
            `/config/MediaCover`, so re-fetchable covers stay out of the config claim's
            backups. An init container moves an existing copy there.
        backups_claim: The claim mounted at `/config/Backups`, so the app's own backup zip
            is backed up while the config claim need not be.
    """
    port = ctx["container_item"]["port"]
    prefix = app.upper()
    ping: Manifest = {
        "path": "/ping",
        "port": port,
        "httpHeaders": copy.deepcopy(PROBE_HOST_HEADER),
    }
    key_env = []
    if api_key_secret is not None:
        key_env = [
            workload.secret_env(f"{prefix}__AUTH__APIKEY", api_key_secret, "api_key")
        ]
    mounts = [
        {"name": f"{app}-config", "mountPath": "/config"},
        {"name": "media", "mountPath": "/data"},
        {"name": f"{app}-run", "mountPath": "/run"},
        {"name": f"{app}-tmp", "mountPath": "/tmp"},
    ]
    volumes = [
        {
            "name": f"{app}-config",
            "persistentVolumeClaim": {"claimName": config_claim},
        },
        {"name": "media", "persistentVolumeClaim": {"claimName": media_claim}},
        # Memory because s6 expects a tmpfs at /run; it counts against the memory limit.
        # kubelet makes it root-owned, which keeps the LSIO init out of its non-root mode.
        {"name": f"{app}-run", "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"}},
        {"name": f"{app}-tmp", "emptyDir": {}},
    ]
    init: Manifest = {}
    if mediacover_dest is not None:
        mounts.append(
            {
                "name": "media",
                "mountPath": "/config/MediaCover",
                "subPath": mediacover_dest,
            }
        )
        init["initContainers"] = [
            workload.relocate_dir_init(
                ctx,
                "relocate-mediacover",
                workload.built_image(ctx, app),
                f"{app}-config",
                "/config/MediaCover",
                "media",
                mediacover_dest,
            )
        ]
    if backups_claim is not None:
        mounts.append({"name": f"{app}-backups", "mountPath": "/config/Backups"})
        volumes.append(
            {
                "name": f"{app}-backups",
                "persistentVolumeClaim": {"claimName": backups_claim},
            }
        )
    container = {
        "name": app,
        "image": workload.built_image(ctx, app),
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        # The s6 privilege-drop set.
        "securityContext": workload.hardened_security_context(
            add=["CHOWN", "SETUID", "SETGID", "FOWNER", "DAC_OVERRIDE"],
        ),
        "env": [
            # Still read: the init re-owns /config to abc on every start.
            *workload.lsio_env(ctx),
            {"name": "S6_READ_ONLY_ROOT", "value": "1"},
            # The image points TMPDIR at /run/<app>-temp, on the memory-backed /run. The
            # scheduled backup copies the whole database there before zipping it.
            {"name": "TMPDIR", "value": "/tmp"},
            {"name": f"{prefix}__LOG__LEVEL", "value": log_level},
            {"name": f"{prefix}__LOG__ROTATE", "value": log_rotate},
            # Usage analytics to servarr.com, which are on by default.
            {"name": f"{prefix}__LOG__ANALYTICSENABLED", "value": "false"},
            *login_env(ctx),
            allowed_hosts_env(ctx, allowed_hosts_extra),
            *key_env,
        ],
        # The database stores absolute in-container paths, so a media tree mounted anywhere
        # but /data still loads the library and fails every import.
        "volumeMounts": mounts,
        # 6x the slowest boot seen (31 s), so it cannot kill a migration; liveness waits for it.
        "startupProbe": {"httpGet": ping, "periodSeconds": 10, "failureThreshold": 18},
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
                    **init,
                    "containers": [
                        container,
                        exportarr(ctx, app, exportarr_image, additional_metrics),
                    ],
                    "volumes": volumes,
                },
            },
        },
    }


def login_env(ctx: Context) -> list[Manifest]:
    """The env entries that decide who meets the login form of the role's app.

    A client on a local address skips the form and a public one gets it, both behind
    Authelia. The values are pinned here, so a reset config.xml cannot change them.

    The app reads the client's address from `X-Forwarded-For` only when the request comes
    from a trusted network. A request that carries the header from anywhere else gets the
    form, so without the third entry every client of Traefik does.

    DECIDED: trust the pod network, where Traefik runs, and no wider range (operator,
    2026-12-22, #12797). Traefik's pod address changes on every reschedule, so no narrower
    range holds. It gives a pod nothing new: one that sends no header already skips the
    form, and the app's caller fence is what keeps pods out.
    """
    prefix = ctx["container_item"]["name"].upper()
    return [
        {"name": f"{prefix}__AUTH__METHOD", "value": "Forms"},
        {"name": f"{prefix}__AUTH__REQUIRED", "value": "DisabledForLocalAddresses"},
        {"name": f"{prefix}__SERVER__TRUSTEDNETWORKS", "value": ctx["k3s_pod_cidr"]},
    ]


def allowed_hosts_env(ctx: Context, extra: Sequence[str] = ()) -> Manifest:
    """The env entry that turns on the role's app's Allowed Hosts list.

    The list is every Host header the app is reached by: its Service's names, its routes,
    then `extra`. With it set, the app answers 400 to any other Host, except `localhost` and
    the pod's own hostname, and logs it only at debug level. So a caller by IP needs its
    address in `extra`. The port is not part of a match. The app's probes then send
    `PROBE_HOST_HEADER`.
    """
    entry, namespace, domain = (
        ctx["container_item"],
        ctx["k8s_namespace"],
        ctx["domain"],
    )
    app = entry["name"]
    host = entry.get("hostname", app)
    public = ctx["k8s_public_route"] and entry.get("public_route", True)
    hosts = [
        app,
        f"{app}.{namespace}",
        f"{app}.{namespace}.svc",
        f"{app}.{namespace}.svc.cluster.local",
        f"{host}.local.{domain}",
        *([f"{host}.{domain}"] if public else []),
        *extra,
    ]
    return {"name": f"{app.upper()}__SERVER__ALLOWEDHOSTS", "value": ",".join(hosts)}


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
            collector sits behind it, publishing `sonarr_episode_monitored_total`,
            `_unmonitored_total` and `_quality_total` at two more API calls per series per
            scrape.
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
            # Without a CPU limit the namespace LimitRange default of 2 CPUs applies.
            # DECIDED: size this cap against the CFS quota per PERIOD, never against the
            # average rate. The sidecar does all its work in one burst per scrape, so a 24h
            # mean of ~0.5 millicores hides a burst that a per-period quota throttles. 100m
            # is 10ms of CPU per 100ms period and sonarr's scrape costs 25-86ms, so it
            # spills across 4-7 periods and is throttled. 500m is 50ms per period, so most
            # sonarr scrapes fit in one. It is a limit, so an idle sidecar costs no more.
            "limits": {"cpu": "500m", "memory": "64Mi"},
        },
    }


def key_digest8(ctx: Context, keys: Sequence[str]) -> str:
    """The first 8 hex digits of the sha256 of `keys`' lines in `cluster-vars.source`.

    The lines hold each key's ciphertext, so the digest moves when a key rotates and no
    value enters the hash. A Job that embeds it reruns on a rotation that changes nothing
    else in its role's render.

    Args:
        ctx: The role's render context.
        keys: The SOPS keys, whose lines are joined by newlines in this order.

    Raises:
        ValueError: `cluster-vars.source` holds no line for one of `keys`.
    """
    source = cluster_vars_source_path(Path(ctx["role_path"])).read_text().splitlines()
    lines = []
    for key in keys:
        found = [line for line in source if line.split()[:1] == [key]]
        if not found:
            raise ValueError(f"cluster-vars.source holds no {key}")
        lines += found
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:8]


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
    app's `netpol_from` admits it.

    DECIDED: the script and the declared values come from arr-notification's files, which
    the app's builder reads, not from the renderer. The read puts those files in each app's
    render, so a change there redeploys all four apps. A renderer argument for one role's
    script would be a special case for four readers.

    DECIDED: the API key comes from `<app>-exportarr`, which the app's own render applies,
    as sonarr's verify Job does (its `builder.py` says why). The webhook has no such Secret,
    so `<app>-notification`, which `notification_secret` writes, carries it by
    substitution. That placeholder makes `<app>-verify` substitute, which gives it
    `substituteFrom` and the `cluster-vars` edge.

    DECIDED: the spec also embeds the `cluster-vars.source` digest of
    `arr_discord_webhook_url`, so a rotation of that key alone renames the Job and the seed
    writes the new URL into the app's database. The rendered `<app>-notification` Secret
    cannot carry it: it reads a placeholder in the placeholder render and a stub in the
    stub render, and neither moves when the key rotates.

    The role hands them to `digest_job`, which hashes them into the Job's name.

    The caller reads arr-notification's two files, so that the role's own builder holds its
    edge to that role, where `lib.k8s_lookups` reads it.

    Args:
        ctx: The render context of the role's `verify(ctx)`.
        defaults_text: The text of arr-notification's `defaults/main.yml`.
        script_text: The text of arr-notification's `files/seed_arr_notification.py`,
            with its trailing whitespace stripped. The ConfigMap's name hashes the text.
        deployment_digest8: `renderer_lib.digest8.digest8` of the app's Deployment, which renames the Job
            whenever the Deployment changes.

    Raises:
        ValueError: `cluster-vars.source` holds no line for the webhook key.
    """
    app = ctx["container_item"]["name"]
    defaults = as_object(
        yaml_fast.safe_load(defaults_text), "arr-notification defaults"
    )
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
        {"name": "ARR_WEBHOOK_DIGEST8", "value": key_digest8(ctx, [WEBHOOK_KEY])},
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
