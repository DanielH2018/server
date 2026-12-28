"""longhorn-restore-drill's manifests: the daily job, its script, its stamps and its fences."""

from renderer.builders import workload
from renderer.builders.payload import payload
from renderer.builders.role import Context, Manifest
from renderer.template_filters.longhorn_groups import longhorn_backup_name

NAME = "longhorn-restore-drill"
RBAC = "rbac.authorization.k8s.io"


def _confined(at: str) -> str:
    """CEL that holds when the securityContext at `at` sets no `Unconfined` profile."""
    profiles = " && ".join(
        f"(!has({at}.{profile}) || !({at}.{profile}.type == 'Unconfined'))"
        for profile in ("seccompProfile", "appArmorProfile")
    )
    return f"(!has({at}) || ({profiles}))"


# The annotation is the older spelling of a container's appArmorProfile.
_NO_UNCONFINED_PROFILE = (
    "!variables.isPodCreate || (\n"
    f"  {_confined('object.spec.securityContext')}\n"
    f"  && variables.podContainers.all(c, {_confined('c.securityContext')})\n"
    "  && (!has(object.metadata.annotations) || object.metadata.annotations.all(k,\n"
    "    !k.startsWith('container.apparmor.security.beta.kubernetes.io/')\n"
    "    || !(object.metadata.annotations[k] == 'unconfined'))))"
)


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "admission-policy.yaml": admission_policy(ctx),
        "cronjob.yaml": [cronjob(ctx)],
        "rbac.yaml": rbac(ctx),
        "script-configmap.yaml": [script_configmap(ctx)],
        "stamps-configmap.yaml": [stamps_configmap(ctx)],
    }


def _metadata(ctx: Context) -> Manifest:
    return {"name": NAME, "namespace": ctx["k8s_namespace"]}


def cronjob(ctx: Context) -> Manifest:
    """The daily drill, whose scheduled run is the post-deploy gate.

    `concurrencyPolicy: Forbid`: both runners name their restore `restore-drill-${PVC}` and
    `cleanup()` deletes it, so two runs would tear down each other's. `homelab/gate:
    schedule` makes the scheduled run the gate, and with no Job yet it passes for one
    schedule period.
    """
    uid = ctx["longhorn_restore_drill_uid"]
    container = {
        "name": NAME,
        "image": ctx["k8s_kubectl_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["bash", "/config/longhorn-restore-drill.sh"],
        # kubectl's discovery cache goes under $HOME, and the image has no home for this uid.
        "env": [{"name": "HOME", "value": "/tmp"}],
        "securityContext": workload.hardened_security_context(),
        "volumeMounts": [
            {
                "name": "longhorn-restore-drill-code",
                "mountPath": "/config",
                "readOnly": True,
            },
            {"name": "longhorn-restore-drill-tmp", "mountPath": "/tmp"},
        ],
        "resources": workload.container_resources(
            cpu_limit=ctx["longhorn_restore_drill_cpu_limit"],
            mem_limit=ctx["longhorn_restore_drill_mem_limit"],
            cpu_request=ctx["longhorn_restore_drill_cpu_request"],
            mem_request=ctx["longhorn_restore_drill_mem_request"],
        ),
    }
    labels = {"labels": {"app": NAME}}
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {**_metadata(ctx), "annotations": {"homelab/gate": "schedule"}},
        "spec": {
            "schedule": ctx["k3s_longhorn_restore_drill_cron"],
            "timeZone": "Etc/UTC",
            "suspend": False,
            "concurrencyPolicy": "Forbid",
            "startingDeadlineSeconds": ctx[
                "longhorn_restore_drill_starting_deadline_seconds"
            ],
            "successfulJobsHistoryLimit": 3,
            "failedJobsHistoryLimit": 3,
            "jobTemplate": {
                "metadata": labels,
                "spec": {
                    "activeDeadlineSeconds": ctx[
                        "longhorn_restore_drill_deadline_seconds"
                    ],
                    "ttlSecondsAfterFinished": ctx[
                        "longhorn_restore_drill_job_ttl_seconds"
                    ],
                    # No retry: the script retries a failed volume itself, once, on the
                    # next slot.
                    "backoffLimit": 0,
                    "template": {
                        "metadata": labels,
                        "spec": {
                            "restartPolicy": "Never",
                            "enableServiceLinks": False,
                            "serviceAccountName": NAME,
                            "automountServiceAccountToken": True,
                            "terminationGracePeriodSeconds": ctx[
                                "longhorn_restore_drill_grace_seconds"
                            ],
                            "priorityClassName": "homelab-best-effort",
                            "securityContext": {
                                "runAsNonRoot": True,
                                "runAsUser": uid,
                                "runAsGroup": uid,
                                "seccompProfile": {"type": "RuntimeDefault"},
                            },
                            "containers": [container],
                            "volumes": [
                                {
                                    "name": "longhorn-restore-drill-code",
                                    "configMap": {"name": NAME},
                                },
                                {"name": "longhorn-restore-drill-tmp", "emptyDir": {}},
                            ],
                        },
                    },
                },
            },
        },
    }


def stamps_configmap(ctx: Context) -> Manifest:
    """The drill's state: the rotation, retry and seen stamps, which the script writes.

    The object renders with no data. `ssa: IfNotPresent` makes Flux create it once and never
    revert the drill's writes, where every reconcile would otherwise empty the keys.
    `prune: disabled` keeps it when a render drops it: a revert or a render bug would
    delete state no render can restore. The prune-exemption list names it.

    No Namespace object renders beside it, because a second writer of `homelab` next to the
    renderer's shared `homelab-namespace` kind (`scripts/renderer/renderer_lib/namespace.py`)
    is forbidden.
    """
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": "longhorn-restore-drill-stamps",
            "namespace": ctx["k8s_namespace"],
            "annotations": {
                "kustomize.toolkit.fluxcd.io/ssa": "IfNotPresent",
                "kustomize.toolkit.fluxcd.io/prune": "disabled",
            },
        },
    }


def script_configmap(ctx: Context) -> Manifest:
    """The drill's script, which the CronJob mounts at /config and runs with bash.

    The shell-template gate renders and lints the same template, so the script that runs is
    the script that gate checked. No secret goes in here: the pod's ServiceAccount is the
    drill's only identity.

    The script's `${VAR}` expansions reach the pod untouched because this tag's render holds
    no cluster-vars placeholder, so its Kustomization carries no `postBuild` and Flux
    substitutes nothing. `tests/longhorn/test_longhorn_restore_drill_deadline.py` holds that.
    """
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": _metadata(ctx),
        "data": {
            "longhorn-restore-drill.sh": payload(ctx, "longhorn-restore-drill.sh.j2")
        },
    }


def admission_policy(ctx: Context) -> list[Manifest]:
    """The policy that narrows the drill's writes past what RBAC can, and its binding.

    `rbac` grants create, patch and delete on every PersistentVolume, Longhorn Volume and
    claim, and create and delete on every pod in its namespace, because RBAC cannot match a
    name prefix. Each validation is the shape `templates/longhorn-restore-drill.sh.j2`
    creates. `tests/k8s/rbac/test_rbac_against_script_drill.py` holds the policy to every
    PV, Volume, PVC and pod write the script makes.

    The match condition names the drill's ServiceAccount alone, so a rule can refuse only
    the drill: Flux and the controllers never meet it. `failurePolicy: Fail` makes an
    evaluation error a refusal, which the drill reports as a `FAIL:` line carrying kubectl's
    message.

    - A PV's volumeHandle must equal its name. Name and driver alone would let a
      `restore-drill-` PV point at a live Longhorn volume. A pod's claims must carry the
      prefix for the same reason.
    - A claim must bind the PV of its own name and carry no data source, because a
      dataSource or dataSourceRef clones a live claim.
    - A Volume must sit in the no-backup group, or the daily backup tick would back up a
      leftover the sweep then cannot delete the Backup of. It carries no dataSource either,
      because a Longhorn `vol://` or `snap://` source clones a live volume.
    - The probe pod sets `automountServiceAccountToken: false`, so admission injects no
      token volume and the pod's volumes can be an allowlist.
    - A pod carries no label but `run`, the one `kubectl run` sets, so it matches no app's
      selector. It adds no capability and sets no `Unconfined` seccomp or AppArmor profile,
      at pod level, at container level or in the AppArmor annotation.
    """
    account = f"system:serviceaccount:{ctx['k8s_namespace']}:{NAME}"
    group = longhorn_backup_name("no_backup_group")
    label = f"'{longhorn_backup_name('label_prefix')}{group}'"

    def rule(
        group: str, version: str, resource: str, operations: list[str]
    ) -> Manifest:
        return {
            "apiGroups": [group],
            "apiVersions": [version],
            "resources": [resource],
            "operations": operations,
        }

    writes = ["CREATE", "UPDATE", "DELETE"]
    core = "request.resource.group == ''"
    policy = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingAdmissionPolicy",
        "metadata": {"name": NAME},
        "spec": {
            "failurePolicy": "Fail",
            "matchConstraints": {
                "resourceRules": [
                    rule("", "v1", "persistentvolumes", writes),
                    rule("", "v1", "pods", ["CREATE", "DELETE"]),
                    rule("", "v1", "persistentvolumeclaims", writes),
                    rule("longhorn.io", "v1beta2", "volumes", writes),
                ]
            },
            "matchConditions": [
                {
                    "name": "restore-drill-service-account",
                    "expression": f"request.userInfo.username == '{account}'",
                }
            ],
            "variables": [
                {
                    "name": "isPV",
                    "expression": f"{core} && request.resource.resource == 'persistentvolumes'",
                },
                {
                    "name": "isPVCWrite",
                    "expression": f"{core} && request.resource.resource == "
                    "'persistentvolumeclaims' && request.operation != 'DELETE'",
                },
                {
                    "name": "isVolumeWrite",
                    "expression": "request.resource.group == 'longhorn.io' && "
                    "request.resource.resource == 'volumes' && "
                    "request.operation != 'DELETE'",
                },
                {
                    "name": "isPodCreate",
                    "expression": "request.resource.resource == 'pods' && "
                    "request.operation == 'CREATE'",
                },
                {
                    "name": "name",
                    "expression": "request.operation == 'DELETE' ? "
                    "oldObject.metadata.name : object.metadata.name",
                },
                {
                    "name": "podContainers",
                    "expression": "object.spec.containers + "
                    "(has(object.spec.initContainers) ? object.spec.initContainers : [])",
                },
            ],
            "validations": [
                {
                    "expression": "variables.name.startsWith('restore-drill-')",
                    "message": "the restore drill writes only objects named restore-drill-*",
                },
                {
                    "expression": "!variables.isPV || request.operation == 'DELETE' || "
                    "(has(object.spec.csi) && object.spec.csi.driver == 'driver.longhorn.io'\n"
                    " && object.spec.csi.volumeHandle == object.metadata.name)",
                    "message": "a restore drill PV is a driver.longhorn.io CSI volume "
                    "whose volumeHandle is its own name",
                },
                {
                    "expression": "!variables.isPVCWrite || (has(object.spec.volumeName) "
                    "&& object.spec.volumeName == object.metadata.name\n"
                    " && !has(object.spec.dataSource) && !has(object.spec.dataSourceRef))",
                    "message": "a restore drill claim binds the restore-drill-* PV of its "
                    "own name and clones no data source",
                },
                {
                    "expression": "!variables.isVolumeWrite || "
                    f"(has(object.metadata.labels) && {label} in object.metadata.labels\n"
                    f" && object.metadata.labels[{label}] == 'enabled'\n"
                    " && (!has(object.spec.dataSource) || object.spec.dataSource == ''))",
                    "message": f"a restore drill Longhorn Volume carries the {group} "
                    "backup group label and clones no data source",
                },
                {
                    "expression": "!variables.isPodCreate || variables.podContainers.all(c, "
                    "!has(c.securityContext) || !has(c.securityContext.privileged) || "
                    "!c.securityContext.privileged)",
                    "message": "a restore drill pod runs no privileged container",
                },
                {
                    "expression": "!variables.isPodCreate || variables.podContainers.all(c,\n"
                    "  !has(c.securityContext)\n"
                    "  || !has(c.securityContext.capabilities)\n"
                    "  || !has(c.securityContext.capabilities.add)\n"
                    "  || c.securityContext.capabilities.add == [])",
                    "message": "a restore drill pod adds no Linux capability",
                },
                {
                    "expression": "!variables.isPodCreate || !has(object.metadata.labels) || "
                    "object.metadata.labels.all(k, k == 'run')",
                    "message": "a restore drill pod carries no label but run",
                },
                {
                    "expression": _NO_UNCONFINED_PROFILE,
                    "message": "a restore drill pod sets no Unconfined seccomp or AppArmor "
                    "profile",
                },
                {
                    "expression": "!variables.isPodCreate || "
                    "(!(has(object.spec.hostNetwork) && object.spec.hostNetwork)\n"
                    " && !(has(object.spec.hostPID) && object.spec.hostPID)\n"
                    " && !(has(object.spec.hostIPC) && object.spec.hostIPC))",
                    "message": "a restore drill pod shares no host namespace",
                },
                {
                    "expression": "!variables.isPodCreate || "
                    "((!has(object.spec.serviceAccountName) || "
                    "object.spec.serviceAccountName == 'default')\n"
                    " && has(object.spec.automountServiceAccountToken) && "
                    "!object.spec.automountServiceAccountToken)",
                    "message": "a restore drill pod runs as the default ServiceAccount "
                    "and mounts no token",
                },
                {
                    "expression": "!variables.isPodCreate || !has(object.spec.volumes) || "
                    "object.spec.volumes.all(v, has(v.emptyDir)\n"
                    "  || (has(v.persistentVolumeClaim) && "
                    "v.persistentVolumeClaim.claimName.startsWith('restore-drill-')))",
                    "message": "a restore drill pod mounts only emptyDir volumes and "
                    "restore-drill-* claims",
                },
                {
                    "expression": "!variables.isPodCreate || variables.podContainers.all(c,\n"
                    "  (!has(c.env) || c.env.all(e, !has(e.valueFrom) || "
                    "!has(e.valueFrom.secretKeyRef)))\n"
                    "  && (!has(c.envFrom) || c.envFrom.all(f, !has(f.secretRef))))",
                    "message": "a restore drill pod reads no Secret into its environment",
                },
            ],
        },
    }
    binding = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingAdmissionPolicyBinding",
        "metadata": {"name": NAME},
        "spec": {"policyName": NAME, "validationActions": ["Deny"]},
    }
    return [policy, binding]


def rbac(ctx: Context) -> list[Manifest]:
    """The drill's identity, whose rules are the calls its script makes and nothing else.

    `tests/k8s/rbac/test_rbac_against_script.py` derives that set from the script and holds
    these rules to it.

    `list` and `watch` sit beside `delete` on each kind `cleanup()` deletes, because kubectl
    waits for the object to go with a list and a watch, and skips the wait without an error
    when either is Forbidden. The probe pod is then gone before the PVC delete, the PVC
    before the PV, and the PV before the Volume, the order the script's teardown relies on.

    RBAC cannot narrow `create` by name, and `resourceNames` match exact names only, so the
    PV and Volume grants cannot be scoped to the `restore-drill-` prefix. `admission_policy`
    holds the PV, Volume, PVC and pod writes to that prefix. The Role in the drill's
    namespace covers every claim the drill can pick. A backed-up claim in another namespace
    fails its slot as Forbidden, and check 8 reports it unproven after the coverage window.

    The stamp ConfigMap grant is `get` and `patch` on that one name. `create` is absent
    because the tag renders the ConfigMap, and the script fails with `stamp ConfigMap
    absent` when it is not there.

    Longhorn records why a restore failed only in an event on the Volume, so the `events` grant
    is what lets the drill tell a refusal by B2 from a bad backup.
    """
    namespace = ctx["k8s_namespace"]
    subjects = [{"kind": "ServiceAccount", "name": NAME, "namespace": namespace}]
    everything = ["get", "list", "watch", "create", "patch", "delete"]

    def rule(group: str, resource: str, verbs: list[str]) -> Manifest:
        return {"apiGroups": [group], "resources": [resource], "verbs": verbs}

    def role(namespace: str, rules: list[Manifest]) -> list[Manifest]:
        metadata = {"name": NAME, "namespace": namespace}
        return [
            {
                "apiVersion": f"{RBAC}/v1",
                "kind": "Role",
                "metadata": metadata,
                "rules": rules,
            },
            {
                "apiVersion": f"{RBAC}/v1",
                "kind": "RoleBinding",
                "metadata": metadata,
                "roleRef": {"apiGroup": RBAC, "kind": "Role", "name": NAME},
                "subjects": subjects,
            },
        ]

    return [
        {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": _metadata(ctx)},
        *role(
            namespace,
            [
                rule("", "pods", ["create", "get", "list", "watch", "delete"]),
                rule("", "pods/log", ["get"]),
                rule("", "persistentvolumeclaims", everything),
                {
                    "apiGroups": [""],
                    "resources": ["configmaps"],
                    "resourceNames": ["longhorn-restore-drill-stamps"],
                    "verbs": ["get", "patch"],
                },
            ],
        ),
        *role(
            "longhorn-system",
            [
                rule("longhorn.io", "backups", ["get", "list"]),
                rule("longhorn.io", "backuptargets", ["get"]),
                rule("longhorn.io", "volumes", everything),
                rule("", "events", ["list"]),
            ],
        ),
        {
            "apiVersion": f"{RBAC}/v1",
            "kind": "ClusterRole",
            "metadata": {"name": NAME},
            "rules": [rule("", "persistentvolumes", everything)],
        },
        {
            "apiVersion": f"{RBAC}/v1",
            "kind": "ClusterRoleBinding",
            "metadata": {"name": NAME},
            "roleRef": {"apiGroup": RBAC, "kind": "ClusterRole", "name": NAME},
            "subjects": subjects,
        },
    ]
