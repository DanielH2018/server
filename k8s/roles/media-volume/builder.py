"""media-volume's StorageClass and the local PersistentVolume every media workload mounts."""

from renderer.builders.role import Context, Manifest


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "pv.yaml": [persistent_volume(ctx)],
        "storageclass.yaml": [storage_class(ctx)],
    }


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
