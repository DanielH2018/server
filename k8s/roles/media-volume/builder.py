"""media-volume's StorageClass and the local PersistentVolume every media workload mounts."""

from renderer.builders.payload import role_file
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest8 import digest8
from renderer.renderer_lib.digest_job import digest_job, verify_sa


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "pv.yaml": [persistent_volume(ctx)],
        "storageclass.yaml": [storage_class(ctx)],
    }


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """The hardlink probe Job of `media-volume-verify`, which mounts the claim at `/data`.

    DECIDED: the spec embeds a digest of the rendered PersistentVolume and StorageClass,
    because the role renders no Deployment whose roll could rename the Job. Those two
    documents are what the probe tests: the path, the node pin and the binding. The Job
    re-runs only when that render changes, so a regression with no render change, such as a
    claim rebound by hand, waits for the next one.

    The pod dials nothing and execs into nothing, so it needs no fence peer.
    """
    docs = ctx["manifests_documents"]
    script = "media_volume_verify.py"
    job = digest_job(
        ctx,
        "media-volume-verify",
        script,
        role_file(ctx, f"files/{script}", rstrip=False),
        # A second attempt of a deterministic filesystem test tells nothing the first did not.
        # The claim binds only once this pod schedules, so a Pending pod hitting the deadline
        # means the PV's node pin is wrong, not the hardlink.
        {"backoffLimit": 0, "activeDeadlineSeconds": 300},
        [
            {"name": "VERIFY_DATA", "value": "/data"},
            {
                "name": "MEDIA_VOLUME_RENDER_DIGEST8",
                "value": digest8(docs["pv.yaml"] + docs["storageclass.yaml"]),
            },
        ],
        verify_legs=True,
        # Deliberately no fsGroup: the kubelet would chown the whole library on every mount.
        pod_security={
            "runAsNonRoot": True,
            "runAsUser": ctx["puid"],
            "runAsGroup": ctx["pgid"],
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        # The whole claim at /data, as every mounter sees it: torrents/ and media/ inside.
        volumes=[
            (
                {
                    "name": "media",
                    "persistentVolumeClaim": {"claimName": ctx["media_volume_claim"]},
                },
                {"name": "media", "mountPath": "/data"},
            )
        ],
    )
    # No Role: the Job reads no API and execs into no pod.
    return {"job.yaml": job, "rbac.yaml": [verify_sa(ctx, "media-volume-verify")]}


def persistent_volume(ctx: Context) -> Manifest:
    claim = ctx["media_volume_claim"]
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolume",
        "metadata": {"name": claim},
        "spec": {
            # Advisory: no quota enforces it. See media_volume_size in the role defaults.
            "capacity": {"storage": ctx["media_volume_size"]},
            # RWX is accurate: the node pin puts every pod on the one node that bind-mounts
            # one directory. RWO would also work but misdescribe the intent.
            "accessModes": ["ReadWriteMany"],
            # Retain: deleting the claim must not delete an unbacked library. Deleting the PVC
            # leaves the PV Released with a stale claimRef UID, so a same-named PVC will not
            # rebind until it is cleared:
            # k3s kubectl patch pv media-data -p '{"spec":{"claimRef":null}}'
            "persistentVolumeReclaimPolicy": "Retain",
            "storageClassName": ctx["media_volume_storage_class"],
            # `local`, not `hostPath`: it supports nodeAffinity, so the scheduler enforces
            # the pin.
            "local": {"path": ctx["media_volume_host_path"]},
            "nodeAffinity": {
                "required": {
                    "nodeSelectorTerms": [
                        {
                            "matchExpressions": [
                                {
                                    "key": "kubernetes.io/hostname",
                                    "operator": "In",
                                    "values": [ctx["k8s_primary_node"]],
                                }
                            ]
                        }
                    ]
                }
            },
            # Pre-bound by name, so no other claim of the same class and size can capture it.
            "claimRef": {"namespace": ctx["k8s_namespace"], "name": claim},
        },
    }


def storage_class(ctx: Context) -> Manifest:
    return {
        "apiVersion": "storage.k8s.io/v1",
        "kind": "StorageClass",
        "metadata": {"name": ctx["media_volume_storage_class"]},
        "provisioner": "kubernetes.io/no-provisioner",
        # The claim binds only once the consuming pod's node is known, so a pod that cannot
        # run on the primary node stays Pending.
        "volumeBindingMode": "WaitForFirstConsumer",
        "reclaimPolicy": "Retain",
    }
