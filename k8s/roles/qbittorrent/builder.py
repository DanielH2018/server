"""qbittorrent's manifests, behind its WireGuard sidecar, and its two Flux Jobs.

`verify(ctx)` writes the Jobs of `qbittorrent-verify`, which Flux applies once the
`qbittorrent` Kustomization reads Ready. Both run `files/qbittorrent_job.py` and exec into no
pod, so their ServiceAccount has no Role and their pods mount no token.
"""

from renderer.builders import edge, servarr, wireguard, workload
from renderer.builders.payload import opaque_secret, role_file
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest8 import digest8
from renderer.renderer_lib.digest_job import (
    named_job,
    script_configmap,
    script_container,
    verify_sa,
)
from renderer.template_filters.homepage_tiles import netpol_callers

VERIFY_SA = "qbittorrent-verify"
JOB_SCRIPT = "qbittorrent_job.py"
PREFS_CHECK = "qbittorrent-prefs-check"
RUN = "qbittorrent-run"
TMP = "qbittorrent-tmp"

# The Secrets the pod mounts, each field's SOPS key under its name. Each is a file, not an
# env var, so the value stays out of the container environment. Store each value without
# surrounding whitespace: init-envfile does not strip a trailing newline.
POD_SECRETS = {
    "qbittorrent-mullvad": {"key": "wireguard_interface_private_key"},
    # A Secret of its own: Flux would type an all-digit value as a number, so it ships as
    # the SOPS manifest `mullvad-account-secret.yaml`.
    "qbittorrent-mullvad-account": {"account": "mullvad_account"},
}


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    entry = ctx["container_item"]
    return {
        "configmap-netns-reset.yaml": [netns_reset(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "mullvad-account-secret.yaml": [pod_secret(ctx, "qbittorrent-mullvad-account")],
        # Keep traefik listed: it covers a pod lacking the baseline label, which only this
        # fence selects. qbittorrent-reach-probe is the verify Job's control, so fencing it
        # out makes the check meaningless.
        "networkpolicy.yaml": [
            edge.networkpolicy(
                ctx,
                entry["name"],
                ctx["qbittorrent_k8s_webui_port"],
                netpol_callers(entry),
            )
        ],
        "prefs-check-configmap.yaml": [prefs_check_configmap(ctx)],
        "prefs-check-cronjob.yaml": [prefs_check_cronjob(ctx)],
        "prefs-check-secret.yaml": [prefs_check_secret(ctx)],
        "secret.yaml": [pod_secret(ctx, "qbittorrent-mullvad")],
        # An alias for the `wireguard:8080` host the *arr databases store; the same pod.
        "service-wireguard.yaml": [
            webui_service(ctx, "wireguard", ctx["qbittorrent_k8s_webui_port"])
        ],
        "service.yaml": [webui_service(ctx, "qbittorrent", entry["port"])],
    }


def webui_service(ctx: Context, name: str, port: int) -> Manifest:
    target = ctx["qbittorrent_k8s_webui_port"]
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        "spec": {
            "selector": {"app": "qbittorrent"},
            "ports": [{"name": "webui", "port": port, "targetPort": target}],
        },
    }


def netns_reset(ctx: Context) -> Manifest:
    return wireguard.netns_reset_configmap(
        ctx, "qbittorrent", role_file(ctx, "files/netns-reset.sh")
    )


def pod_secret(ctx: Context, name: str) -> Manifest:
    """The `POD_SECRETS` Secret `name`, each value quoted as a string.

    Never the value's own type: SOPS types `mullvad_account` int, and the API server refuses
    an int as a `stringData` value.
    """
    return opaque_secret(
        ctx, name, {field: f"{ctx[key]}" for field, key in POD_SECRETS[name].items()}
    )


def deployment(ctx: Context) -> Manifest:
    port = ctx["qbittorrent_k8s_webui_port"]
    torrenting = ctx["qbittorrent_k8s_torrenting_port"]
    sidecar = wireguard.sidecar(
        ctx,
        "qbittorrent",
        image=ctx["qbittorrent_k8s_wireguard_image"],
        mod=ctx["qbittorrent_k8s_mullvad_mod"],
        secret_mount=ctx["qbittorrent_k8s_secret_mount"],
        location=ctx["qbittorrent_k8s_mullvad_location"],
        lan_networks=ctx["qbittorrent_k8s_lan_networks"],
        cpu_limit=ctx["qbittorrent_k8s_wg_cpu_limit"],
        mem_limit=ctx["qbittorrent_k8s_wg_mem_limit"],
        cpu_request=ctx["qbittorrent_k8s_wg_cpu_request"],
        mem_request=ctx["qbittorrent_k8s_wg_mem_request"],
    )
    container = {
        "name": "qbittorrent",
        "image": workload.built_image(ctx, "qbittorrent"),
        "imagePullPolicy": "IfNotPresent",
        "ports": [
            {"containerPort": port, "name": "webui"},
            {"containerPort": torrenting, "name": "torrent"},
        ],
        # Read-only root: the init skips its PUID/PGID usermod, so the image bakes abc's ids
        # from the estate (templates/Dockerfile.j2). The torrents tree on media-data is owned
        # by the estate uid, mode 2775 and 2755, so abc must be that uid to write a download.
        # DECIDED: a baked uid over LSIO's non-root mode (runAsUser plus a /run chowned to it).
        # LSIO does not support non-root on a read-only root; bazarr's builder has the rest.
        "securityContext": workload.hardened_security_context(
            add=["CHOWN", "SETUID", "SETGID", "FOWNER", "DAC_OVERRIDE"],
        ),
        "env": [
            # Still read: the sidecar's egress gate fences PUID, and the init re-owns /config.
            *workload.lsio_env(ctx),
            {"name": "S6_READ_ONLY_ROOT", "value": "1"},
            {"name": "UMASK_SET", "value": "022"},
            {"name": "WEBUI_PORT", "value": str(port)},
            {"name": "TORRENTING_PORT", "value": str(torrenting)},
        ],
        "volumeMounts": [
            {"name": "qbittorrent-config", "mountPath": "/config"},
            # A subPath, so this container sees only torrents/ out of the shared volume.
            {
                "name": "media",
                "mountPath": "/data/torrents",
                "subPath": ctx["qbittorrent_k8s_torrents_subpath"],
            },
            {"name": RUN, "mountPath": "/run"},
            {"name": TMP, "mountPath": "/tmp"},
        ],
        "readinessProbe": {
            "httpGet": {"path": "/", "port": port},
            "initialDelaySeconds": 10,
            "periodSeconds": 10,
        },
        # Looser than the sidecar's liveness on purpose: the kill-switch iptables live in
        # the pod netns, which restarting this container cannot reset; a persisting wedge
        # needs the sidecar's restart.
        "livenessProbe": {
            "httpGet": {"path": "/", "port": port},
            "initialDelaySeconds": 60,
            "periodSeconds": 60,
            "timeoutSeconds": 15,
            "failureThreshold": 10,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["qbittorrent_k8s_cpu_limit"],
            mem_limit=ctx["qbittorrent_k8s_mem_limit"],
            cpu_request=ctx["qbittorrent_k8s_cpu_request"],
            mem_request=ctx["qbittorrent_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "qbittorrent", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # Recreate: the RWO claim is held by the outgoing pod.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "qbittorrent"}},
            "template": {
                "metadata": {
                    "labels": {"app": "qbittorrent", "netpol-baseline": "enforced"}
                },
                "spec": {
                    **workload.pod_shell("homelab-standard"),
                    **wireguard.src_valid_mark(),
                    "initContainers": [sidecar],
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "qbittorrent-config",
                            "persistentVolumeClaim": {
                                "claimName": ctx["qbittorrent_k8s_claim"]
                            },
                        },
                        {
                            "name": "media",
                            "persistentVolumeClaim": {
                                "claimName": ctx["qbittorrent_k8s_media_claim"]
                            },
                        },
                        wireguard.mullvad_volume("qbittorrent"),
                        wireguard.netns_reset_volume("qbittorrent"),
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


def prefs_check_configmap(ctx: Context) -> Manifest:
    """The drift check's code: `prefs_check.py` and the `apply_prefs.py` it imports.

    No secret goes in here. The WebUI login reaches the pod from the
    `qbittorrent-prefs-check` Secret through `secretKeyRef`.
    """
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": PREFS_CHECK, "namespace": ctx["k8s_namespace"]},
        "data": {
            "prefs_check.py": role_file(ctx, "files/prefs_check.py") + "\n",
            "apply_prefs.py": role_file(ctx, "files/apply_prefs.py") + "\n",
        },
    }


def prefs_check_secret(ctx: Context) -> Manifest:
    """The WebUI login as `QBT_CREDENTIALS`: the username, a newline, then the password.

    One value holding both, never a field each. A field whose whole value is one secret is
    a standalone placeholder under Flux, which would add both keys to qbittorrent's row in
    the renderer's `standalone_secret_keys.json`. Two lines never collide: the WebUI's login
    form takes neither field across a line break.

    Its own Secret, not a field of `qbittorrent-mullvad`: the sidecar mounts that one at
    /mullvad, so a field added there would land there as a file.
    """
    return opaque_secret(
        ctx,
        PREFS_CHECK,
        {
            "credentials": f"{ctx['qbittorrent_username']}\n"
            f"{ctx['qbittorrent_password']}"
        },
    )


def prefs_check_cronjob(ctx: Context) -> Manifest:
    container = {
        "name": PREFS_CHECK,
        "image": ctx["qbittorrent_k8s_prefs_check_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", "/config/prefs_check.py"],
        "env": [
            {"name": "QBT_URL", "value": webui_url(ctx)},
            # The ConfigMap mount is read-only, so Python cannot write __pycache__ there.
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
            workload.secret_env("QBT_CREDENTIALS", PREFS_CHECK, "credentials"),
        ],
        "securityContext": workload.hardened_security_context(),
        "volumeMounts": [
            {
                "name": "qbittorrent-prefs-check-code",
                "mountPath": "/config",
                "readOnly": True,
            }
        ],
        "resources": workload.container_resources(
            cpu_limit=ctx["qbittorrent_k8s_prefs_check_cpu_limit"],
            mem_limit=ctx["qbittorrent_k8s_prefs_check_mem_limit"],
            cpu_request=ctx["qbittorrent_k8s_prefs_check_cpu_request"],
            mem_request=ctx["qbittorrent_k8s_prefs_check_mem_request"],
        ),
    }
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {"name": PREFS_CHECK, "namespace": ctx["k8s_namespace"]},
        "spec": {
            "schedule": ctx["qbittorrent_k8s_prefs_check_schedule"],
            # The host cron ran on daniel-box's clock, which is Etc/UTC.
            "timeZone": "Etc/UTC",
            "concurrencyPolicy": "Forbid",
            # A missed day is not made up: the next run reports the same drift.
            "startingDeadlineSeconds": 3600,
            "successfulJobsHistoryLimit": 1,
            "failedJobsHistoryLimit": 2,
            "jobTemplate": {
                "metadata": {"labels": {"app": PREFS_CHECK}},
                "spec": {
                    "activeDeadlineSeconds": ctx[
                        "qbittorrent_k8s_prefs_check_deadline_seconds"
                    ],
                    "ttlSecondsAfterFinished": ctx[
                        "qbittorrent_k8s_prefs_check_job_ttl_seconds"
                    ],
                    # No retry: a pod retry would log in again, and the next run is a day
                    # away anyway.
                    "backoffLimit": 0,
                    "template": {
                        "metadata": {
                            "labels": {
                                "app": PREFS_CHECK,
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
                                    "name": "qbittorrent-prefs-check-code",
                                    "configMap": {"name": PREFS_CHECK},
                                }
                            ],
                        },
                    },
                },
            },
        },
    }


def webui_url(ctx: Context) -> str:
    return f"http://qbittorrent.{ctx['k8s_namespace']}.svc.cluster.local:{ctx['qbittorrent_k8s_webui_port']}"


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "job.yaml": verify_job(ctx),
        "prefs.yaml": prefs_job(ctx),
        "rbac.yaml": [verify_sa(ctx, VERIFY_SA)],
    }


def roll_digest8(ctx: Context) -> str:
    """A digest of every input that rolls qbittorrent's pod.

    DECIDED: the inputs are the ones `checksum/restart` hashes under Flux
    (`scripts/renderer/renderer_lib/restart.py`): the Deployment, the netns-reset ConfigMap,
    the shape of each Secret the pod mounts, and the `cluster-vars.source` digest of each
    key those Secrets read. The Deployment alone would miss a netns-reset edit and a key
    rotation, both of which roll the pod. Each Job's spec embeds this, so every change that
    rolls the pod renames both Jobs and Flux runs them again.
    """
    keys = [key for fields in POD_SECRETS.values() for key in fields.values()]
    return digest8(
        [
            deployment(ctx),
            netns_reset(ctx),
            POD_SECRETS,
            servarr.key_digest8(ctx, keys),
        ]
    )


def verify_job(ctx: Context) -> list[Manifest]:
    """The verify checks: the WebUI's reach, the sidecar's mod cache, and the tunnel.

    DECIDED: the pod carries `app: qbittorrent-reach-probe`, the label of the `kubectl run`
    pod this Job replaced, not `qbittorrent-verify`. qbittorrent's `netpol_from` already
    lists that label, so the fence admits the Job with no inventory edit, and the label
    still names one caller doing one thing: dialing the WebUI from the pod CIDR.

    The caller census: the pod dials qbittorrent's WebUI port through the role-owned fence,
    and `qbittorrent_k8s_verify_egress_url` outside the cluster, which no egress policy
    here fences. It also mounts `qbittorrent-config` read-only at the sidecar's `modcache`
    subPath. The claim is a Longhorn ReadWriteOnce volume, which pods on one node share, so
    the pod requires qbittorrent's node.
    """
    return script_job(
        ctx,
        "qbittorrent-verify",
        # A flaky check fails rather than passing on a retry, and a retry would log in
        # again.
        head={"backoffLimit": 0, "activeDeadlineSeconds": 300},
        app="qbittorrent-reach-probe",
        scheduling={
            # The ReadWriteOnce config claim attaches to one node, so the Job runs where
            # qbittorrent runs.
            "affinity": {
                "podAffinity": {
                    "requiredDuringSchedulingIgnoredDuringExecution": [
                        {
                            "labelSelector": {"matchLabels": {"app": "qbittorrent"}},
                            "topologyKey": "kubernetes.io/hostname",
                        }
                    ]
                }
            },
        },
        run_as=(ctx["puid"], ctx["pgid"]),
        container="verify",
        env=[
            {"name": "QBT_JOB", "value": "verify"},
            {"name": "QBT_URL", "value": webui_url(ctx)},
            workload.secret_env("QBT_CREDENTIALS", PREFS_CHECK, "credentials"),
            {"name": "EGRESS_URL", "value": ctx["qbittorrent_k8s_verify_egress_url"]},
            {"name": "MODCACHE_DIR", "value": "/modcache"},
            {"name": "QBITTORRENT_ROLL_DIGEST8", "value": roll_digest8(ctx)},
        ],
        # The wireguard sidecar's own mount of its mod cache: the same claim and subPath.
        mounts=[
            {
                "name": "config",
                "mountPath": "/modcache",
                "subPath": "modcache",
                "readOnly": True,
            }
        ],
        volumes=[
            {
                "name": "config",
                "persistentVolumeClaim": {
                    "claimName": ctx["qbittorrent_k8s_claim"],
                    "readOnly": True,
                },
            }
        ],
        annotations={"homelab/job-kind": "verify"},
    )


def prefs_job(ctx: Context) -> list[Manifest]:
    """The prefs apply, a post-apply mutation Job on every revision that rolls the pod.

    It writes the keys of the script's `DESIRED` that differ from the live preferences and
    reads them back. `qbittorrent-verify` starts once the `qbittorrent` Kustomization reads
    Ready, which is after the sidecar's five-minute startup window, so the Job meets a
    serving WebUI. A roll is when a reverted `qbittorrent-config` claim meets a new pod, and
    the apply writes nothing when the preferences already match.

    DECIDED: the pod carries `app: qbittorrent-prefs-check`, the drift check's label, which
    qbittorrent's `netpol_from` already lists. Both pods log in to the WebUI and read the
    same preferences; this one also writes the keys that differ. The caller census is the
    drift check's: one dial, to qbittorrent's WebUI port, through the role-owned fence.
    """
    return script_job(
        ctx,
        "qbittorrent-prefs",
        # No retry: each rejected login counts toward web_ui_max_auth_fail_count (5).
        head={"backoffLimit": 0, "activeDeadlineSeconds": 180},
        app=PREFS_CHECK,
        scheduling={},
        run_as=(65534, 65534),
        container="apply-prefs",
        env=[
            {"name": "QBT_JOB", "value": "apply-prefs"},
            {"name": "QBT_URL", "value": webui_url(ctx)},
            workload.secret_env("QBT_CREDENTIALS", PREFS_CHECK, "credentials"),
            {"name": "QBITTORRENT_ROLL_DIGEST8", "value": roll_digest8(ctx)},
        ],
        mounts=[],
        volumes=[],
        annotations={
            "homelab/job-kind": "mutation",
            "homelab/rerun-safe": "k8s/roles/qbittorrent/tests/test_qbittorrent_job.py"
            "::test_a_second_apply_writes_nothing",
        },
    )


def script_job(
    ctx: Context,
    name: str,
    *,
    head: Manifest,
    app: str,
    scheduling: Manifest,
    run_as: tuple[int, int],
    container: str,
    env: list[Manifest],
    mounts: list[Manifest],
    volumes: list[Manifest],
    annotations: dict[str, str],
) -> list[Manifest]:
    """A ConfigMap of `qbittorrent_job.py` and the Job that runs it, each named by a digest.

    Both Jobs run as `qbittorrent-verify` under a label of the fence's callers, which
    `digest_job` cannot write: it labels a pod with its ServiceAccount.
    """
    namespace = ctx["k8s_namespace"]
    scripts = script_configmap(
        namespace,
        name,
        {
            "flux_job_connect.py": ctx["flux_job_connect"],
            JOB_SCRIPT: role_file(ctx, f"files/{JOB_SCRIPT}", rstrip=False),
        },
    )
    spec = {
        **head,
        "template": {
            "metadata": {"labels": {"app": app}},
            "spec": {
                "serviceAccountName": VERIFY_SA,
                # The Job reads the WebUI, not the Kubernetes API, so its pod holds no token.
                "automountServiceAccountToken": False,
                "restartPolicy": "Never",
                "enableServiceLinks": False,
                **scheduling,
                "securityContext": {
                    "runAsNonRoot": True,
                    "runAsUser": run_as[0],
                    "runAsGroup": run_as[1],
                    "seccompProfile": {"type": "RuntimeDefault"},
                },
                "containers": [
                    script_container(
                        ctx, container, "/job", JOB_SCRIPT, env, mounts=mounts
                    )
                ],
                "volumes": [
                    {
                        "name": "script",
                        "configMap": {"name": scripts["metadata"]["name"]},
                    },
                    *volumes,
                ],
            },
        },
    }
    return [scripts, named_job(namespace, name, spec, annotations)]
