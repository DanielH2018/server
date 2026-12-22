"""slskd's manifests: slskd, Soularr and track-fetch behind their own Mullvad tunnel."""

from renderer.builders import edge, wireguard, workload
from renderer.builders.payload import opaque_secret, payload, role_file
from renderer.builders.role import Context, Manifest


# The first start is a mod install plus up to 5 minutes on the wg0 gate, which leaves no
# margin in 600s.
ROLLOUT_TIMEOUT = "900s"
# A `mullvad_account` rotation rolls this pod.
OUTSIDE_SECRETS = {"qbittorrent-mullvad-account": ["mullvad_account"]}


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "configmap-netns-reset.yaml": [
            wireguard.netns_reset_configmap(
                ctx,
                "slskd",
                role_file(ctx, "files/netns-reset.sh", role="qbittorrent"),
            )
        ],
        "configmap-options.yaml": [options_configmap(ctx)],
        "configmap-track-fetch.yaml": [track_fetch_configmap(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "secret-soularr.yaml": [soularr_secret(ctx)],
        "service.yaml": [edge.default_service(ctx)],
    }


def options_configmap(ctx: Context) -> Manifest:
    """slskd's YAML options. Search retention has no environment variable, only this key."""
    kept = ctx["slskd_k8s_transfer_retention_minutes"]
    outcomes = "".join(
        f"      {outcome}: {kept}\n"
        for outcome in ("succeeded", "errored", "cancelled")
    )
    options = (
        "transfers:\n"
        "  upload:\n"
        f"    slots: {ctx['slskd_k8s_upload_slots']}\n"
        f"    speed_limit: {ctx['slskd_k8s_upload_speed_limit_kib']}\n"
        "retention:\n"
        f"  search: {ctx['slskd_k8s_search_retention_minutes']}\n"
        "  transfers:\n"
        "    upload:\n" + outcomes + "    download:\n" + outcomes
    )
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "slskd-options", "namespace": ctx["k8s_namespace"]},
        "data": {"slskd.yml": options},
    }


def track_fetch_configmap(ctx: Context) -> Manifest:
    """The track-fetch sidecar's script and the modules it imports, mounted at /app.

    The pod names the ConfigMap, so the renderer's `checksum/restart` hashes it and an edit
    to any of these files rolls the pod.
    """
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "slskd-track-fetch", "namespace": ctx["k8s_namespace"]},
        "data": {
            name: role_file(ctx, f"files/{name}") + "\n"
            for name in ("track_fetch.py", "track_titles.py", "downloads_dir.py")
        },
    }


def soularr_secret(ctx: Context) -> Manifest:
    """Soularr's `config.ini`, a Secret because it carries Lidarr's API key.

    Its slskd `api_key` is a placeholder: slskd runs with `SLSKD_NO_AUTH`, whose passthrough
    scheme accepts any key, but Soularr refuses to start without one.
    """
    return opaque_secret(
        ctx,
        "slskd-soularr",
        {
            "lidarr_api_key": f"{ctx['lidarr_api_key']}",
            "config.ini": payload(ctx, "config/soularr.ini.j2"),
        },
    )


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    uid = ctx["slskd_k8s_uid"]
    downloads = ctx["slskd_k8s_downloads_dir"]
    incomplete = ctx["slskd_k8s_incomplete_dir"]
    share = ctx["slskd_k8s_share_library"]
    torrents = {"name": "media", "mountPath": "/data/torrents", "subPath": "torrents"}
    tz = {"name": "TZ", "value": ctx["tz"]}
    soularr_resources = workload.container_resources(
        cpu_limit=ctx["slskd_k8s_soularr_cpu_limit"],
        mem_limit=ctx["slskd_k8s_soularr_mem_limit"],
        cpu_request=ctx["slskd_k8s_soularr_cpu_request"],
        mem_request=ctx["slskd_k8s_soularr_mem_request"],
    )
    sidecar = wireguard.sidecar(
        ctx,
        "slskd",
        image=ctx["slskd_k8s_wireguard_image"],
        mod=ctx["slskd_k8s_mullvad_mod"],
        secret_mount=ctx["slskd_k8s_secret_mount"],
        location=ctx["slskd_k8s_mullvad_location"],
        lan_networks=ctx["slskd_k8s_lan_networks"],
        dns=ctx["slskd_k8s_mullvad_dns"],
        cpu_limit=ctx["slskd_k8s_wg_cpu_limit"],
        mem_limit=ctx["slskd_k8s_wg_mem_limit"],
        cpu_request=ctx["slskd_k8s_wg_cpu_request"],
        mem_request=ctx["slskd_k8s_wg_mem_request"],
    )
    dirs = {
        # slskd refuses to start until both directories exist, and it never creates them.
        "name": "slskd-dirs",
        "image": ctx["slskd_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["mkdir", "-p", downloads, incomplete],
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=uid, run_as_group=uid
        ),
        "volumeMounts": [torrents],
        "resources": soularr_resources,
    }
    slskd = {
        "name": "slskd",
        "image": ctx["slskd_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=uid, run_as_group=uid
        ),
        "env": [
            workload.secret_env("SLSKD_SLSK_USERNAME", "slskd-soulseek", "username"),
            workload.secret_env("SLSKD_SLSK_PASSWORD", "slskd-soulseek", "password"),
            # Authelia gates the UI and the NetworkPolicy admits only traefik; Soularr uses
            # localhost.
            {"name": "SLSKD_NO_AUTH", "value": "true"},
            {"name": "SLSKD_NO_HTTPS", "value": "true"},
            {"name": "SLSKD_REMOTE_CONFIGURATION", "value": "false"},
            {"name": "SLSKD_CONFIG", "value": "/etc/slskd/slskd.yml"},
            {"name": "SLSKD_DOWNLOADS_DIR", "value": downloads},
            {"name": "SLSKD_INCOMPLETE_DIR", "value": incomplete},
            *([{"name": "SLSKD_SHARED_DIR", "value": "/music"}] if share else []),
            tz,
        ],
        "volumeMounts": [
            {"name": "slskd-config", "mountPath": "/app"},
            {"name": "slskd-options", "mountPath": "/etc/slskd", "readOnly": True},
            # The single-file bundle extracts its native libraries into
            # DOTNET_BUNDLE_EXTRACT_BASE_DIR, which the image sets to /.net on the root.
            {"name": "slskd-bundle", "mountPath": "/.net"},
            {"name": "slskd-tmp", "mountPath": "/tmp"},
            # torrents/ only, as qbittorrent mounts it: slskd needs no write access to the
            # library.
            torrents,
            *(
                [
                    {
                        "name": "media",
                        "mountPath": "/music",
                        "subPath": "media/music",
                        "readOnly": True,
                    }
                ]
                if share
                else []
            ),
        ],
        "readinessProbe": {
            "tcpSocket": {"port": port},
            "initialDelaySeconds": 10,
            "periodSeconds": 10,
        },
        # DECIDED: liveness fails on a server connection held in Disconnecting, not on a
        # logged-out one. slskd can hang mid-disconnect, never raising Disconnected, so its
        # own reconnect never runs and every search returns 409; only a restart clears it.
        # Logged-out is ordinary: reconnect backoff reaches 5 minutes, and a DNS outage
        # held it for 24.
        "livenessProbe": {
            "exec": {
                "command": [
                    "sh",
                    "-c",
                    f"server=$(wget -q -T 4 -O - http://127.0.0.1:{port}/api/v0/server)"
                    ' || exit 1; case "$server" in *\'"state":"Disconnecting"\'*)'
                    " exit 1;; esac",
                ]
            },
            "initialDelaySeconds": 60,
            "periodSeconds": 60,
            "timeoutSeconds": 5,
            "failureThreshold": 5,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["slskd_k8s_cpu_limit"],
            mem_limit=ctx["slskd_k8s_mem_limit"],
            cpu_request=ctx["slskd_k8s_cpu_request"],
            mem_request=ctx["slskd_k8s_mem_request"],
        ),
    }
    soularr = {
        "name": "soularr",
        "image": ctx["slskd_k8s_soularr_image"],
        "imagePullPolicy": "IfNotPresent",
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=uid, run_as_group=uid
        ),
        "env": [
            {"name": "SCRIPT_INTERVAL", "value": ctx["slskd_k8s_soularr_interval"]},
            {"name": "WEBUI_ENABLED", "value": "false"},
            tz,
        ],
        "volumeMounts": [
            {"name": "soularr-data", "mountPath": "/data"},
            {
                "name": "soularr-config",
                "mountPath": "/data/config.ini",
                "subPath": "config.ini",
                "readOnly": True,
            },
            # Renames finished download folders before Lidarr imports them.
            torrents,
        ],
        "resources": soularr_resources,
    }
    track_fetch = {
        "name": "track-fetch",
        "image": ctx["slskd_k8s_track_fetch_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["python", "/app/track_fetch.py"],
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=uid, run_as_group=uid
        ),
        "env": [
            {
                "name": "LIDARR_URL",
                "value": f"http://lidarr.{ctx['k8s_namespace']}.svc.cluster.local:8686",
            },
            workload.secret_env("LIDARR_API_KEY", "slskd-soularr", "lidarr_api_key"),
            {"name": "SLSKD_URL", "value": f"http://127.0.0.1:{port}"},
            {"name": "DOWNLOADS_DIR", "value": downloads},
            {"name": "STATE_FILE", "value": "/state/track-fetch.json"},
            {
                "name": "DRY_RUN",
                "value": str(ctx["slskd_k8s_track_fetch_dry_run"]).lower(),
            },
            {
                "name": "UNLINKED_DAYS",
                "value": str(ctx["slskd_k8s_unlinked_download_days"]),
            },
            {"name": "PYTHONUNBUFFERED", "value": "1"},
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
            tz,
        ],
        "volumeMounts": [
            {"name": "track-fetch-script", "mountPath": "/app", "readOnly": True},
            # The claim's root, which slskd writes as the same uid; the state file sits
            # beside it.
            {"name": "slskd-config", "mountPath": "/state"},
            torrents,
            {"name": "track-fetch-tmp", "mountPath": "/tmp"},
        ],
        # track_fetch.py touches /tmp/heartbeat after every cycle, failed or not; a stale
        # one means the loop hung.
        "livenessProbe": {
            "exec": {
                "command": [
                    "python",
                    "-c",
                    "import os,sys,time; sys.exit(0 if time.time()"
                    "-os.stat('/tmp/heartbeat').st_mtime<3600 else 1)",
                ]
            },
            "initialDelaySeconds": 1800,
            "periodSeconds": 300,
            "failureThreshold": 3,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["slskd_k8s_track_fetch_cpu_limit"],
            mem_limit=ctx["slskd_k8s_track_fetch_mem_limit"],
            cpu_request=ctx["slskd_k8s_track_fetch_cpu_request"],
            mem_request=ctx["slskd_k8s_track_fetch_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "slskd", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # The config claim is ReadWriteOnce on single-replica Longhorn.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "progressDeadlineSeconds": int(ROLLOUT_TIMEOUT.removesuffix("s")),
            "selector": {"matchLabels": {"app": "slskd"}},
            "template": {
                "metadata": {"labels": {"app": "slskd", "netpol-baseline": "enforced"}},
                "spec": {
                    **workload.pod_shell("homelab-standard"),
                    **wireguard.src_valid_mark(),
                    "initContainers": [sidecar, dirs],
                    "containers": [slskd, soularr, track_fetch],
                    "volumes": [
                        {
                            "name": "track-fetch-script",
                            "configMap": {"name": "slskd-track-fetch"},
                        },
                        {"name": "track-fetch-tmp", "emptyDir": {}},
                        {"name": "slskd-bundle", "emptyDir": {"sizeLimit": "256Mi"}},
                        {"name": "slskd-tmp", "emptyDir": {"sizeLimit": "256Mi"}},
                        {
                            "name": "slskd-config",
                            "persistentVolumeClaim": {
                                "claimName": ctx["slskd_k8s_claim"]
                            },
                        },
                        {
                            "name": "media",
                            "persistentVolumeClaim": {
                                "claimName": ctx["slskd_k8s_media_claim"]
                            },
                        },
                        wireguard.mullvad_volume("slskd"),
                        wireguard.netns_reset_volume("slskd"),
                        {
                            "name": "slskd-options",
                            "configMap": {"name": "slskd-options"},
                        },
                        {"name": "soularr-data", "emptyDir": {}},
                        {
                            "name": "soularr-config",
                            "secret": {
                                "secretName": "slskd-soularr",
                                # 0444, not 0400: Soularr runs as uid 1000 and configparser
                                # silently skips an unreadable file.
                                "defaultMode": 0o444,
                            },
                        },
                    ],
                },
            },
        },
    }
