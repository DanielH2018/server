"""longhorn's own manifests: Settings, the no-backup class, NetworkPolicies and three admission policies.

The Longhorn control plane itself is the vendored `files/upstream/longhorn.yaml`, which the
renderer copies beside these files.
"""

import json

from lib.k8s_conditions import ConditionStatus
from lib.longhorn_lib.longhorn_backups import NO_BACKUP_GROUP
from renderer.builders.role import Context, Manifest

NAMESPACE = "longhorn-system"

# Where upstream publishes every image its manifest names.
IMAGE_PREFIX = "docker.io/longhornio/"

# A timeout on a forward-only tag writes DEPLOY_HOLD, so 10m covers a cold-pull version bump
# across two sequential pods plus driver-deployer, ui and global-manager (`wait: true`).
ROLLOUT_TIMEOUT = "10m"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "detach-after-unmount.yaml": detach_after_unmount(),
        "instance-manager-tolerations.yaml": instance_manager_tolerations(),
        "longhorn-images.yaml": longhorn_images(),
        "networkpolicy-metrics.yaml": [metrics_policy()],
        "networkpolicy-ui.yaml": [ui_policy(ctx)],
        "settings.yaml": settings(ctx),
        "storageclass-nobackup.yaml": [nobackup_class()],
    }


def _setting(name: str, value: object) -> Manifest:
    """One Setting, whose `value` the schema types as a string.

    A map is the compact JSON the manager stores. With any other spacing, or as a bare
    value, the manager would store the wrong thing and Longhorn would ignore it.
    """
    return {
        "apiVersion": "longhorn.io/v1beta2",
        "kind": "Setting",
        "metadata": {"name": name, "namespace": NAMESPACE},
        "value": (
            json.dumps(value, separators=(",", ":"))
            if isinstance(value, dict)
            else str(value)
        ),
    }


def _per_engine(value: object) -> dict[str, str]:
    """A DataEngineSpecific setting's value: the same string for the v1 and v2 engines."""
    return {"v1": str(value), "v2": str(value)}


def settings(ctx: Context) -> list[Manifest]:
    """The ten Settings this repo pins, each from the defaults key that says why.

    The manager creates every Setting with its upstream default, so Flux server-side applies
    `value` over a live object. The manager keeps its own annotation and status on each one,
    and this render declares neither, so Flux never takes them.
    """

    def memory_request(key: str) -> dict[str, dict[str, str]]:
        # `requests` alone. The manager compares each entry with the live container's
        # `resources` field by field, and an empty `limits: {}` never equals the absent
        # `limits` the API server returns, so it would rewrite the workloads on every tick.
        return {"requests": {"memory": str(ctx[key])}}

    sidecar = memory_request("k3s_longhorn_csi_sidecar_memory_request")
    node_sidecar = memory_request("k3s_longhorn_csi_node_sidecar_memory_request")
    return [
        _setting(
            "default-replica-count", _per_engine(ctx["k3s_longhorn_replica_count"])
        ),
        _setting(
            "snapshot-data-integrity",
            _per_engine(ctx["k3s_longhorn_snapshot_data_integrity"]),
        ),
        _setting(
            "snapshot-data-integrity-cronjob",
            _per_engine(ctx["k3s_longhorn_snapshot_data_integrity_cronjob"]),
        ),
        _setting(
            "fast-replica-rebuild-enabled",
            _per_engine(ctx["k3s_longhorn_fast_replica_rebuild"]),
        ),
        _setting(
            "allow-recurring-job-while-volume-detached",
            ctx["k3s_longhorn_backup_detached_volumes"],
        ),
        _setting("default-backup-block-size", ctx["k3s_longhorn_backup_block_size"]),
        _setting(
            "allow-collecting-longhorn-usage-metrics", ctx["k3s_longhorn_usage_metrics"]
        ),
        _setting(
            "concurrent-automatic-engine-upgrade-per-node-limit",
            ctx["k3s_longhorn_concurrent_engine_upgrade"],
        ),
        _setting(
            "node-down-pod-deletion-policy",
            ctx["k3s_longhorn_node_down_pod_deletion_policy"],
        ),
        # Every component the manager reads from this Setting: the four CSI sidecar
        # Deployments and the three containers of the longhorn-csi-plugin DaemonSet. The
        # manager clears the resources of a component the map omits and rolls it.
        _setting(
            "system-managed-csi-components-resource-limits",
            {
                "csi-attacher": sidecar,
                "csi-provisioner": sidecar,
                "csi-resizer": sidecar,
                "csi-snapshotter": sidecar,
                "longhorn-csi-plugin": memory_request(
                    "k3s_longhorn_csi_plugin_memory_request"
                ),
                "node-driver-registrar": node_sidecar,
                "longhorn-liveness-probe": node_sidecar,
            },
        ),
    ]


def nobackup_class() -> Manifest:
    """The `longhorn-nobackup` StorageClass, whose volumes join no backup job.

    `daily-backup` claims the `default` group, which Longhorn applies only to a volume with
    no recurring-job label, so the `no-backup` group, which has no RecurringJob, takes that
    slot. A PVC's labels reach its Volume CR only when the claim carries
    `recurring-job.longhorn.io/source: enabled`, which none here does, so the class parameter is
    the way.
    """
    return {
        "kind": "StorageClass",
        "apiVersion": "storage.k8s.io/v1",
        "metadata": {
            "name": "longhorn-nobackup",
            # Recreates the class on an immutable change, which is safe for bound PVCs.
            "annotations": {"kustomize.toolkit.fluxcd.io/force": "enabled"},
        },
        "provisioner": "driver.longhorn.io",
        "allowVolumeExpansion": True,
        "reclaimPolicy": "Delete",
        "volumeBindingMode": "Immediate",
        # No numberOfReplicas, so `default-replica-count` stays the one source.
        "parameters": {
            "staleReplicaTimeout": "30",
            "fromBackup": "",
            "fsType": "ext4",
            "dataLocality": "disabled",
            "unmapMarkSnapChainRemoved": "ignored",
            "disableRevisionCounter": "true",
            "dataEngine": "v1",
            "recurringJobSelector": json.dumps(
                [{"name": NO_BACKUP_GROUP, "isGroup": True}], separators=(",", ":")
            ),
        },
    }


def instance_manager_tolerations() -> list[Manifest]:
    """Keeps an instance-manager pod on a node that goes away, by a mutation at its creation.

    The API server's DefaultTolerationSeconds plugin gives every pod 300 s on the two taints of
    a lost node. Past that, Kubernetes queues the pod's deletion, and the kubelet carries it out
    when the node returns, under engines that still serve mounted volumes. The plugin runs before
    this policy and skips a pod that already tolerates both taints, so a removed limit stays off.

    The mutation only removes `tolerationSeconds`. `tolerations` is an atomic list, so an
    ApplyConfiguration would replace the pod's other tolerations. `Ignore` admits the pod
    unchanged when the expression fails.
    """
    name = "longhorn-instance-manager-tolerations"
    expires = (
        "has(t.tolerationSeconds) && has(t.effect) && t.effect == 'NoExecute' && has(t.key) && "
        "t.key in ['node.kubernetes.io/not-ready', 'node.kubernetes.io/unreachable']"
    )
    policy = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "MutatingAdmissionPolicy",
        "metadata": {"name": name},
        "spec": {
            "failurePolicy": "Ignore",
            "reinvocationPolicy": "Never",
            "matchConstraints": {
                "namespaceSelector": {
                    "matchLabels": {"kubernetes.io/metadata.name": NAMESPACE}
                },
                "objectSelector": {
                    "matchLabels": {"longhorn.io/component": "instance-manager"}
                },
                "resourceRules": [
                    {
                        "apiGroups": [""],
                        "apiVersions": ["v1"],
                        "resources": ["pods"],
                        "operations": ["CREATE"],
                    }
                ],
            },
            "mutations": [
                {
                    "patchType": "JSONPatch",
                    "jsonPatch": {
                        "expression": f"object.spec.tolerations.transformList(i, t, {expires}, "
                        "JSONPatch{op: 'remove', "
                        "path: '/spec/tolerations/' + string(i) + '/tolerationSeconds'})"
                    },
                }
            ],
        },
    }
    binding = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "MutatingAdmissionPolicyBinding",
        "metadata": {"name": name},
        "spec": {"policyName": name},
    }
    return [policy, binding]


def longhorn_images() -> list[Manifest]:
    """Holds the images Longhorn runs to the ones its maker publishes.

    An EngineImage and the image Settings each name one. The match condition finds a Setting by
    its `-image` suffix, so one that a later release adds is covered. An update that keeps the
    image passes, so an object that predates the policy can still be finalized.
    """
    name = "longhorn-images"
    policy = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingAdmissionPolicy",
        "metadata": {"name": name},
        "spec": {
            "failurePolicy": "Fail",
            "matchConstraints": {
                "resourceRules": [
                    {
                        "apiGroups": ["longhorn.io"],
                        "apiVersions": ["v1beta2"],
                        "resources": ["engineimages", "settings"],
                        "operations": ["CREATE", "UPDATE"],
                    }
                ]
            },
            "matchConditions": [
                {
                    "name": "names-an-image",
                    "expression": "request.resource.resource == 'engineimages' || "
                    "object.metadata.name.endsWith('-image')",
                }
            ],
            "variables": [
                {
                    "name": "image",
                    "expression": "request.resource.resource == 'engineimages' ? "
                    "object.spec.image : object.value",
                },
                {
                    "name": "oldImage",
                    "expression": "request.operation == 'CREATE' ? '' : "
                    "(request.resource.resource == 'engineimages' ? "
                    "oldObject.spec.image : oldObject.value)",
                },
            ],
            "validations": [
                {
                    "expression": f"variables.image.startsWith('{IMAGE_PREFIX}') || "
                    "(request.operation == 'UPDATE' && variables.image == variables.oldImage)",
                    "message": f"Longhorn runs only images under {IMAGE_PREFIX}",
                }
            ],
        },
    }
    binding = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingAdmissionPolicyBinding",
        "metadata": {"name": name},
        "spec": {"policyName": name, "validationActions": ["Deny"]},
    }
    return [policy, binding]


def detach_after_unmount() -> list[Manifest]:
    """Stops longhorn-manager from detaching a volume that a healthy node may still be unmounting.

    `cleanupForceDeletedPodResources` in longhorn-manager deletes a VolumeAttachment without a
    look at its node, and a normal pod shutdown can reach it. The refusal leaves the detach to
    Kubernetes, which waits for the unmount. A node that is down, deleted or out of service is
    still detached at once.

    The binding selects every Node and the API server judges each one, so the expression passes
    for a Node other than the attachment's own.
    """
    name = "longhorn-detach-after-unmount"
    account = f"system:serviceaccount:{NAMESPACE}:longhorn-service-account"
    policy = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingAdmissionPolicy",
        "metadata": {"name": name},
        "spec": {
            # A refused delete costs up to 6 minutes, and an admitted one can cost data.
            "failurePolicy": "Fail",
            "paramKind": {"apiVersion": "v1", "kind": "Node"},
            "matchConstraints": {
                "resourceRules": [
                    {
                        "apiGroups": ["storage.k8s.io"],
                        "apiVersions": ["v1"],
                        "resources": ["volumeattachments"],
                        "operations": ["DELETE"],
                    }
                ]
            },
            "matchConditions": [
                {
                    "name": "by-longhorn-manager",
                    "expression": f"request.userInfo.username == '{account}'",
                },
                {
                    "name": "a-longhorn-volume",
                    "expression": "oldObject.spec.attacher == 'driver.longhorn.io'",
                },
            ],
            "validations": [
                {
                    "expression": "params.metadata.name != oldObject.spec.nodeName"
                    " || (has(params.spec.taints) && params.spec.taints.exists(t,"
                    " t.key == 'node.kubernetes.io/out-of-service'))"
                    " || !(has(params.status.conditions) && params.status.conditions.exists(c,"
                    f" c.type == 'Ready' && c.status == '{ConditionStatus.TRUE}'))",
                    "message": "the node is Ready, so Kubernetes detaches the volume after the "
                    "node has unmounted it",
                }
            ],
        },
    }
    binding = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingAdmissionPolicyBinding",
        "metadata": {"name": name},
        "spec": {
            "policyName": name,
            "validationActions": ["Deny"],
            "paramRef": {"selector": {}, "parameterNotFoundAction": "Allow"},
        },
    }
    return [policy, binding]


def metrics_policy() -> Manifest:
    """Admits Prometheus to longhorn-manager's metrics port, and nothing else to anyone.

    Upstream's `longhorn-manager` policy admits Longhorn's own components only, so without
    this one the `longhorn` scrape target is down and volume robustness goes unwatched. It
    is a separate object because NetworkPolicies add up, and an edit to the upstream one
    would be undone by the next refresh of `files/upstream/longhorn.yaml`. Port 9500 also
    serves the unauthenticated manager API, so the peer names the Prometheus pod, not the
    whole observability namespace.
    """
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {
            "name": "longhorn-manager-allow-metrics-scrape",
            "namespace": NAMESPACE,
        },
        "spec": {
            "podSelector": {"matchLabels": {"app": "longhorn-manager"}},
            "policyTypes": ["Ingress"],
            "ingress": [
                {
                    "from": [
                        {
                            **_namespace_peer("observability"),
                            "podSelector": {"matchLabels": {"app": "prometheus"}},
                        }
                    ],
                    "ports": [{"protocol": "TCP", "port": 9500}],
                }
            ],
        },
    }


def ui_policy(ctx: Context) -> Manifest:
    """Fences the Longhorn UI, which proxies the manager API and has no login of its own.

    Upstream's policies select no UI pod, so without this one every pod can dial it and
    skip the Authelia middleware on the `longhorn-ui` role's route. Traefik is the one peer:
    it serves the page, and the `GET /v1/nodes` route homepage's Longhorn widget reads.
    """
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "longhorn-ui", "namespace": NAMESPACE},
        "spec": {
            "podSelector": {"matchLabels": {"app": "longhorn-ui"}},
            "policyTypes": ["Ingress"],
            "ingress": [
                {
                    # The two selectors of one peer AND; separate peers OR.
                    "from": [
                        {
                            **_namespace_peer(ctx["k8s_namespace"]),
                            "podSelector": {"matchLabels": {"app": "traefik"}},
                        }
                    ],
                    "ports": [{"protocol": "TCP", "port": 8000}],
                }
            ],
        },
    }


def _namespace_peer(namespace: str) -> Manifest:
    return {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": namespace}}
    }
