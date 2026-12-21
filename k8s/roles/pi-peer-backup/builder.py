"""pi-peer-backup's manifests: the nightly pull, its identity, its two Secrets and its verdict."""

from renderer.builders import workload
from renderer.builders.role import Context, Manifest

NAME = "pi-peer-backup"
RBAC = "rbac.authorization.k8s.io"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "cronjob.yaml": [cronjob(ctx)],
        "rbac.yaml": rbac(ctx),
        "secret.yaml": [secret(ctx)],
        "ssh-key-secret.yaml": [ssh_key_secret(ctx)],
        "verdict-configmap.yaml": [verdict_configmap(ctx)],
    }


def _metadata(ctx: Context, name: str = NAME) -> Manifest:
    return {"name": name, "namespace": ctx["k8s_namespace"]}


def cronjob(ctx: Context) -> Manifest:
    pi = ctx["hosts"]["daniel-pi"]["server_ip"]
    container = {
        "name": NAME,
        "image": workload.built_image(ctx, "pi-peer-backup"),
        "imagePullPolicy": "IfNotPresent",
        "env": [
            {
                "name": "PI_SRC",
                "value": f"{ctx['pi_peer_backup_ssh_user']}@{pi}:{ctx['pi_peer_backup_src_dir']}",
            },
            # Each scheduled run is a fresh pod that reads the Secret at start, so a changed
            # value needs no restart checksum.
            {
                "name": "HC_PING_URL",
                "valueFrom": {
                    "secretKeyRef": {"name": "pi-peer-backup-ssh", "key": "hc_ping_url"}
                },
            },
            {
                "name": "VERDICT_CONFIGMAP",
                "value": ctx["pi_peer_backup_k8s_verdict_configmap"],
            },
            # ssh resolves HOME even with every path given explicitly.
            {"name": "HOME", "value": "/tmp"},
        ],
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": [
            {"name": "pi-peer-backup-data", "mountPath": "/data"},
            {"name": "pi-peer-backup-ssh", "mountPath": "/ssh", "readOnly": True},
            {"name": "pi-peer-backup-tmp", "mountPath": "/tmp"},
        ],
        "resources": workload.container_resources(
            cpu_limit="500m", mem_limit="128Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }
    pod = {
        "restartPolicy": "Never",
        "enableServiceLinks": False,
        # The token is for the verdict export's PATCH alone. The backup never calls the API.
        "serviceAccountName": NAME,
        "automountServiceAccountToken": True,
        "securityContext": {
            "runAsUser": ctx["puid"],
            "runAsGroup": ctx["pgid"],
            "fsGroup": ctx["pgid"],
            "fsGroupChangePolicy": "OnRootMismatch",
        },
        "priorityClassName": "homelab-best-effort",
        "containers": [container],
        "volumes": [
            {
                "name": "pi-peer-backup-data",
                "persistentVolumeClaim": {"claimName": ctx["pi_peer_backup_k8s_claim"]},
            },
            # Both Secrets mount at /ssh. The key has a Secret of its own, because a
            # placeholder cannot carry newlines.
            {
                "name": "pi-peer-backup-ssh",
                "projected": {
                    # Group-readable for the fsGroup. ssh refuses such an identity, so the
                    # script stages a 0400 copy.
                    "defaultMode": 0o440,
                    "sources": [
                        {"secret": {"name": "pi-peer-backup-ssh"}},
                        {"secret": {"name": "pi-peer-backup-ssh-key"}},
                    ],
                },
            },
            {"name": "pi-peer-backup-tmp", "emptyDir": {}},
        ],
    }
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": _metadata(ctx),
        "spec": {
            "schedule": ctx["pi_peer_backup_k8s_schedule"],
            # The local wall-clock slot, so the UTC slot moves with DST.
            "timeZone": ctx["tz"],
            "concurrencyPolicy": "Forbid",
            "successfulJobsHistoryLimit": 1,
            "failedJobsHistoryLimit": 2,
            "jobTemplate": {
                "spec": {
                    "backoffLimit": 1,
                    "activeDeadlineSeconds": 600,
                    "ttlSecondsAfterFinished": ctx[
                        "pi_peer_backup_k8s_job_ttl_seconds"
                    ],
                    "template": {
                        "metadata": {"labels": {"app": NAME}},
                        "spec": pod,
                    },
                }
            },
        },
    }


def rbac(ctx: Context) -> list[Manifest]:
    """The CronJob's identity, which exists for the verdict export's one call.

    `files/pull-pi-peers.sh:export_verdict` sends a merge PATCH of the annotations on the
    verdict ConfigMap. The grant is `patch` alone, because the script sends a bare PATCH:
    the image carries no kubectl, whose `patch` would GET the object first. The grant names
    the object, so the token reaches no other ConfigMap.
    `tests/services/pi_peer_backup/test_pi_peer_backup_verdict_export.py` holds this Role
    to the call.
    """
    return [
        {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": _metadata(ctx)},
        {
            "apiVersion": f"{RBAC}/v1",
            "kind": "Role",
            "metadata": _metadata(ctx),
            "rules": [
                {
                    "apiGroups": [""],
                    "resources": ["configmaps"],
                    "verbs": ["patch"],
                    "resourceNames": [ctx["pi_peer_backup_k8s_verdict_configmap"]],
                }
            ],
        },
        {
            "apiVersion": f"{RBAC}/v1",
            "kind": "RoleBinding",
            "metadata": _metadata(ctx),
            "roleRef": {"apiGroup": RBAC, "kind": "Role", "name": NAME},
            "subjects": [
                {
                    "kind": "ServiceAccount",
                    "name": NAME,
                    "namespace": ctx["k8s_namespace"],
                }
            ],
        },
    ]


def secret(ctx: Context) -> Manifest:
    """The Pi's host key pin and the healthchecks ping URL.

    The pin is committed, so the manifest renders from git alone. After a host key change,
    which the script reports as "host key differs from the committed pin", re-pin by step 9
    of docs/recovery/break-glass.md.
    """
    pi = ctx["hosts"]["daniel-pi"]
    # A bare slug, never `?create=1`: a typo would provision an unwatched check that reads
    # green. The script skips an empty URL.
    ping_url = (
        f"https://hc-ping.com/{ctx['healthchecks_ping_key']}/{NAME}"
        if "healthchecks_ping_key" in ctx
        else ""
    )
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": _metadata(ctx, "pi-peer-backup-ssh"),
        "type": "Opaque",
        "stringData": {
            "known_hosts": f"{pi['server_ip']} {pi['ssh_host_ed25519_key']}",
            "hc_ping_url": ping_url,
        },
    }


def ssh_key_secret(ctx: Context) -> Manifest:
    """The pull key, which ships as a SOPS-encrypted manifest (`render_sops_manifests`).

    Flux strips the newlines from a substituted value, so no placeholder can carry a PEM
    block.
    """
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": _metadata(ctx, "pi-peer-backup-ssh-key"),
        "type": "Opaque",
        "stringData": {"id": ctx["pi_peer_backup_ssh_key"]},
    }


def verdict_configmap(ctx: Context) -> Manifest:
    """The CronJob's exported verdict: annotations the script patches on each nightly run.

    kube-state-metrics exports them as `kube_configmap_annotations`, and the rules in
    observability's `pods` group read them.

    DECIDED: rendered with no annotations, so the annotations have one writer. The object
    must exist before the first run, because RBAC cannot narrow `create` by name and the
    CronJob's Role grants `patch` on this one name only. With no annotation in the render, a
    Flux server-side apply owns none, so it neither removes nor reverts what the script
    wrote. configarr's verdict ConfigMap rests on the same field-ownership argument.
    """
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            **_metadata(ctx, ctx["pi_peer_backup_k8s_verdict_configmap"]),
            "labels": {"app": NAME},
        },
    }
