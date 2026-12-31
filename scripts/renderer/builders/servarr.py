"""The shapes the *arr apps share: their Deployment and exportarr sidecar.

sonarr, radarr and lidarr call `deployment`. prowlarr writes its own Deployment, because it
mounts no media and prefers a node, and takes the sidecar, the direct start, the login env,
the Allowed Hosts env and the log env from here.
"""

import copy
import hashlib
from collections.abc import Sequence

from renderer.builders import workload
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest_job import secret_digests

# Upstream's debug level and 50 log files churn the logs directory, and a backed-up claim ships
# every rewritten block.
LOG_LEVEL = "info"
LOG_ROTATE = "10"
METRICS_PORT = 9707
EXPORTARR_MOUNT = "/opt/exportarr"
# The kubelet sends the pod IP as Host, which Allowed Hosts rejects.
PROBE_HOST_HEADER = [{"name": "Host", "value": "localhost"}]


def deployment(
    ctx: Context,
    app: str,
    *,
    rollout_timeout: str,
    config_claim: str,
    media_claim: str,
    cpu_limit: object,
    mem_limit: object,
    cpu_request: object,
    mem_request: object,
    additional_metrics: bool = False,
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
    uid and gid into abc.

    Args:
        ctx: The role's render context. The port is its entry's.
        app: `sonarr`, `radarr` or `lidarr`. The object's name, both labels, the container,
            the config volume, the `<APP>__*` env keys, the exportarr subcommand and
            the built image's name derive from it.
        rollout_timeout: The role's rollout budget, such as `360s`. It becomes
            `progressDeadlineSeconds`, so the deadline moves with Flux's wait.
        config_claim: The claim that holds the app's database.
        media_claim: The shared media claim.
        cpu_limit: The app container's CPU limit.
        mem_limit: The app container's memory limit.
        cpu_request: The app container's CPU request.
        mem_request: The app container's memory request.
        additional_metrics: Turn on the sidecar's slow collectors (`exportarr`).
        api_key_secret: The Secret whose `api_key` the app adopts as its own API key through
            `<APP>__AUTH__APIKEY`. A fresh app would otherwise mint a key the SOPS copy does
            not match. None leaves the key config.xml holds.
        mediacover_dest: The directory under the media claim's root that holds
            `/config/MediaCover`, so re-fetchable covers stay out of the config claim's
            backups. daniel-box's package creates it, because the kubelet would make a missing
            one as root.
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
        exportarr_volume(ctx),
    ]
    if mediacover_dest is not None:
        mounts.append(
            {
                "name": "media",
                "mountPath": "/config/MediaCover",
                "subPath": mediacover_dest,
            }
        )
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
        # The s6 privilege-drop set, with KILL so root's s6 can signal abc: without it the pod
        # runs out its whole grace and is killed with its database open.
        "securityContext": workload.hardened_security_context(
            add=["CHOWN", "SETUID", "SETGID", "FOWNER", "DAC_OVERRIDE", "KILL"],
        ),
        "env": [
            # Still read: the init re-owns /config to abc on every start.
            *workload.lsio_env(ctx),
            {"name": "S6_READ_ONLY_ROOT", "value": "1"},
            # The image points TMPDIR at /run/<app>-temp, on the memory-backed /run. The
            # scheduled backup copies the whole database there before zipping it.
            {"name": "TMPDIR", "value": "/tmp"},
            *log_env(ctx),
            *login_env(ctx),
            allowed_hosts_env(ctx),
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
            # waits for a volume the old pod has not released. Two instances would also
            # double-run the import jobs.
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
                        exportarr(ctx, app, additional_metrics),
                    ],
                    "volumes": volumes,
                },
            },
        },
    }


def process(app: str, uid: int, gid: int) -> Manifest:
    """The container keys that start `app`'s own program as `uid`, without the image's init.

    The LSIO init starts as root, re-owns `/config` to its own user and drops to it for the
    app. A process that starts as the uid that already owns `/config` needs none of that.
    """
    home = f"/app/{app}/bin"
    return {
        "command": [f"{home}/{app.capitalize()}"],
        "args": ["-nobrowser", "-data=/config"],
        "workingDir": home,
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=uid, run_as_group=gid
        ),
    }


def log_env(ctx: Context) -> list[Manifest]:
    """The env entries that bound the logs of the role's app and turn its usage analytics off."""
    prefix = ctx["container_item"]["name"].upper()
    return [
        {"name": f"{prefix}__LOG__LEVEL", "value": LOG_LEVEL},
        {"name": f"{prefix}__LOG__ROTATE", "value": LOG_ROTATE},
        # Usage analytics to servarr.com, which are on by default.
        {"name": f"{prefix}__LOG__ANALYTICSENABLED", "value": "false"},
    ]


def login_env(ctx: Context) -> list[Manifest]:
    """The env entries that decide who meets the login form of the role's app.

    A client on a local address skips the form and a public one gets it, both behind
    Authelia. The values are pinned here, so a reset config.xml cannot change them.

    The app reads the client's address from `X-Forwarded-For` only when the request comes
    from a trusted network. A request that carries the header from anywhere else gets the
    form, so without the third entry every client of Traefik does.

    DECIDED: trust the pod network, where Traefik runs, and no wider range, because Traefik's pod
    address changes on every reschedule. It gives a pod nothing new: one that sends no header
    already skips the form, and the app's caller fence keeps pods out.
    """
    prefix = ctx["container_item"]["name"].upper()
    return [
        {"name": f"{prefix}__AUTH__METHOD", "value": "Forms"},
        {"name": f"{prefix}__AUTH__REQUIRED", "value": "DisabledForLocalAddresses"},
        {"name": f"{prefix}__SERVER__TRUSTEDNETWORKS", "value": ctx["k3s_pod_cidr"]},
    ]


def allowed_hosts_env(ctx: Context) -> Manifest:
    """The env entry that turns on the role's app's Allowed Hosts list.

    The list is every Host header the app is reached by: its Service's names, then its
    routes. With it set, the app answers 400 to any other Host, except `localhost` and the
    pod's own hostname, and logs it only at debug level. So a caller by IP sends one of the
    names as Host. The port is not part of a match. The app's probes then send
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
    ]
    return {"name": f"{app.upper()}__SERVER__ALLOWEDHOSTS", "value": ",".join(hosts)}


def exportarr(ctx: Context, app: str, additional_metrics: bool = False) -> Manifest:
    """The exportarr metrics sidecar of `app`, which reads the app over `localhost`.

    It shares the pod's network namespace, so it needs no entry in the app's caller fence,
    and the baseline admits Prometheus to its port.

    exportarr exits at every start on an API key that is not 20 to 32 letters and digits, and at
    every scrape when the app's queue API answers with no `pageSize`. So it restarts inside its
    container (`workload.restart_in_place`), which leaves the app in its Service, and it carries
    no probe. `ScrapeTargetDown` on the job `exportarr` reports one that stays down or hangs. Its
    own image holds no shell, so the container runs the alpine image and mounts exportarr's as
    `exportarr_volume`, which the pod must carry.

    Args:
        ctx: The role's render context. The app's port is its entry's.
        app: The exportarr subcommand, which selects the API dialect.
        additional_metrics: Pass `--enable-additional-metrics`. Only sonarr's episode
            collector sits behind it, publishing `sonarr_episode_monitored_total`,
            `_unmonitored_total` and `_quality_total` at two more API calls per series per
            scrape.
    """
    return {
        "name": "exportarr",
        "image": ctx["k8s_alpine_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": [
            "/bin/sh",
            "-c",
            workload.restart_in_place("exportarr", f'{EXPORTARR_MOUNT}/exportarr "$@"'),
            "exportarr",
        ],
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
        "volumeMounts": [
            {"name": "exportarr", "mountPath": EXPORTARR_MOUNT, "readOnly": True}
        ],
        "resources": {
            "requests": {"cpu": "5m", "memory": "24Mi"},
            # Without a CPU limit the namespace LimitRange default of 2 CPUs applies.
            # Memory: twice the peak of lidarr's, because an OOM kill ends the container and takes
            # the app out of its Service.
            #
            # DECIDED: size this cap against the CFS quota per PERIOD, never against the
            # average rate, because the sidecar does all its work in one burst per scrape, which a
            # small per-period quota throttles.
            "limits": {"cpu": "500m", "memory": "128Mi"},
        },
    }


def exportarr_volume(ctx: Context) -> Manifest:
    """The volume that holds exportarr's image, for the pod `exportarr` runs in."""
    return {
        "name": "exportarr",
        "image": {
            "reference": ctx["k8s_exportarr_image"],
            "pullPolicy": "IfNotPresent",
        },
    }


def key_digest8(ctx: Context, keys: Sequence[str]) -> str:
    """The first 8 hex digits of the sha256 of `keys`' ciphertext digests (`secret_digests`).

    The digest moves when a key rotates, and no value enters the hash. A Job that embeds it
    reruns on a rotation that changes nothing else in its role's render.

    Args:
        ctx: The role's render context.
        keys: The SOPS keys. Each gives the line `<key> <digest>`, in this order.

    Raises:
        ValueError: No secret has one of `keys` as its name.
    """
    held = secret_digests(ctx)
    if missing := [key for key in keys if key not in held]:
        raise ValueError(f"no secret is named {missing[0]}")
    lines = [f"{key} {held[key]}" for key in keys]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:8]
