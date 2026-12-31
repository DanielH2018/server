"""The drill's admission policy admits every object the drill writes and refuses each other shape.

The objects are the ones a passing run of the rendered script hands to `kubectl`: the Volume,
PV and claim from its `apply`, and the probe pod from the `--overrides` of its `run` with the
`run` label `kubectl run` adds. Each one is evaluated against every validation, for every
operation the policy matches on its resource, by the CEL evaluator in `tests/_admission_cel.py`.
A refused case changes one field of a real object and expects exactly one validation to refuse it.

Run: uv run pytest tests/longhorn/test_longhorn_restore_drill_admission.py
"""

import copy
import json
import re

import pytest
from _admission_cel import verdicts
from _k8s_render import pod_spec, render_role_template
from _restore_drill import harness
from lib import yaml_fast
from lib.json_types import as_object
from renderer.template_filters.longhorn_groups import longhorn_backup_name

# Each resource the policy matches -> (API group, the kind the drill applies it as).
RESOURCES = {
    "persistentvolumes": ("", "PersistentVolume"),
    "persistentvolumeclaims": ("", "PersistentVolumeClaim"),
    "volumes": ("longhorn.io", "Volume"),
    "pods": ("", "Pod"),
}
REMOVE = object()


def _policy() -> dict:
    docs: list[dict] = [
        as_object(d, "admission-policy.yaml")
        for d in yaml_fast.safe_load_all(
            render_role_template("longhorn-restore-drill", "admission-policy.yaml")
        )
        if d
    ]
    (policy,) = [d for d in docs if d["kind"] == "ValidatingAdmissionPolicy"]
    return policy


def _username(policy: dict) -> str:
    (condition,) = policy["spec"]["matchConditions"]
    match = re.fullmatch(
        r"request\.userInfo\.username == '([^']+)'", condition["expression"]
    )
    assert match, condition
    return match.group(1)


@pytest.fixture(scope="module")
def drill_objects(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict]:
    """The Volume, PV, claim and probe pod a passing drill run creates, keyed by resource."""
    run = harness(tmp_path_factory.mktemp("drill"), ["some-config"])
    proc = run(restore="pass")
    assert proc.returncode == 0, proc.stderr
    applied_docs: list[dict] = [
        as_object(d, "applied.yaml")
        for d in yaml_fast.safe_load_all((run.fixtures / "applied.yaml").read_text())
        if d
    ]
    applied = {d["kind"]: d for d in applied_docs}
    (call,) = [c for c in run.calls if " run " in c]
    name = re.search(r" run (\S+) ", call)
    assert name, call
    overrides = json.loads(call.split("--overrides=", 1)[1])
    metadata = {"name": name.group(1), "labels": {"run": name.group(1)}}
    pod = {"kind": "Pod", "metadata": metadata, **overrides}
    by_kind = {**applied, "Pod": pod}
    return {resource: by_kind[kind] for resource, (_, kind) in RESOURCES.items()}


def _cases(policy: dict) -> list[tuple[str, str]]:
    """Every (resource, operation) the policy matches."""
    cases = [
        (resource, operation)
        for rule in policy["spec"]["matchConstraints"]["resourceRules"]
        for resource in rule["resources"]
        for operation in rule["operations"]
    ]
    assert {resource for resource, _ in cases} == RESOURCES.keys(), cases
    return cases


def _evaluate(
    policy: dict, resource: str, operation: str, obj: dict
) -> dict[str, bool]:
    group, _ = RESOURCES[resource]
    request = {
        "operation": operation,
        "resource": {"group": group, "resource": resource},
        "userInfo": {"username": _username(policy)},
    }
    new = None if operation == "DELETE" else obj
    old = None if operation == "CREATE" else obj
    results = verdicts(policy, request, new, old)
    assert results, "the drill's own ServiceAccount did not meet the match condition"
    return results


def _forms(resource: str, obj: dict) -> list[dict]:
    """`obj` as the drill sends it, and as the API server's admission may pass it on."""
    if resource == "volumes":
        return [obj, _edited(obj, [(("spec", "dataSource"), "")])]
    return _pod_forms(obj) if resource == "pods" else [obj]


def _pod_forms(pod: dict) -> list[dict]:
    defaulted = copy.deepcopy(pod)
    defaulted["spec"]["serviceAccountName"] = "default"
    defaulted["spec"]["securityContext"] = {}
    # LimitRange admission annotates a pod whose containers set no resources.
    defaulted["metadata"]["annotations"] = {"kubernetes.io/limit-ranger": "set"}
    return [pod, defaulted]


def _objects_per_case(
    policy: dict, drill_objects: dict[str, dict]
) -> list[tuple[str, str, dict]]:
    return [
        (resource, operation, obj)
        for resource, operation in _cases(policy)
        for obj in _forms(resource, drill_objects[resource])
    ]


def test_every_write_the_drill_makes_is_admitted(
    drill_objects: dict[str, dict],
) -> None:
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#An admission policy narrows the drill's writes; a test evaluates its CEL
    policy = _policy()
    (cronjob,) = yaml_fast.safe_load_all(
        render_role_template("longhorn-restore-drill", "cronjob.yaml")
    )
    # The CronJob runs as the one account the policy and rbac.yaml name.
    pod = pod_spec(as_object(cronjob, "cronjob.yaml"))
    assert _username(policy).endswith(f":{pod['serviceAccountName']}")
    for resource, operation, obj in _objects_per_case(policy, drill_objects):
        results = _evaluate(policy, resource, operation, obj)
        refused = [message for message, ok in results.items() if not ok]
        assert refused == [], (resource, operation, refused)


LIVE = "pvc-live"
NO_BACKUP_LABEL = longhorn_backup_name("label_prefix") + longhorn_backup_name(
    "no_backup_group"
)
PRIVILEGED = {"securityContext": {"privileged": True}}
UNCONFINED = {"type": "Unconfined"}
APPARMOR_ANNOTATION = "container.apparmor.security.beta.kubernetes.io/postgres"

# (id, resource, operation, edits as (path, value), a fragment of the one refusing message).
# A path step is a key or a list index; REMOVE deletes the key.
REFUSED = [
    (
        "pv-name",
        "persistentvolumes",
        "CREATE",
        [(("metadata", "name"), LIVE), (("spec", "csi", "volumeHandle"), LIVE)],
        "objects named restore-drill-*",
    ),
    (
        "pv-delete-name",
        "persistentvolumes",
        "DELETE",
        [(("metadata", "name"), LIVE)],
        "objects named restore-drill-*",
    ),
    (
        "pv-handle",
        "persistentvolumes",
        "CREATE",
        [(("spec", "csi", "volumeHandle"), LIVE)],
        "volumeHandle is its own name",
    ),
    (
        "pv-handle-update",
        "persistentvolumes",
        "UPDATE",
        [(("spec", "csi", "volumeHandle"), LIVE)],
        "volumeHandle is its own name",
    ),
    (
        "pv-driver",
        "persistentvolumes",
        "CREATE",
        [(("spec", "csi", "driver"), "rancher.io/local-path")],
        "volumeHandle is its own name",
    ),
    (
        "claim-volume-name",
        "persistentvolumeclaims",
        "CREATE",
        [(("spec", "volumeName"), LIVE)],
        "of its own name",
    ),
    (
        "claim-data-source",
        "persistentvolumeclaims",
        "CREATE",
        [(("spec", "dataSource"), {"kind": "PersistentVolumeClaim", "name": LIVE})],
        "of its own name",
    ),
    (
        "claim-data-source-ref",
        "persistentvolumeclaims",
        "UPDATE",
        [(("spec", "dataSourceRef"), {"kind": "PersistentVolumeClaim", "name": LIVE})],
        "of its own name",
    ),
    (
        "claim-delete-name",
        "persistentvolumeclaims",
        "DELETE",
        [(("metadata", "name"), LIVE)],
        "objects named restore-drill-*",
    ),
    (
        "volume-label-missing",
        "volumes",
        "CREATE",
        [(("metadata", "labels", NO_BACKUP_LABEL), REMOVE)],
        "backup group label",
    ),
    (
        "volume-label-value",
        "volumes",
        "UPDATE",
        [(("metadata", "labels", NO_BACKUP_LABEL), "disabled")],
        "backup group label",
    ),
    (
        "volume-data-source",
        "volumes",
        "CREATE",
        [(("spec", "dataSource"), f"vol://{LIVE}")],
        "backup group label",
    ),
    (
        "volume-delete-name",
        "volumes",
        "DELETE",
        [(("metadata", "name"), LIVE)],
        "objects named restore-drill-*",
    ),
    (
        "pod-delete-name",
        "pods",
        "DELETE",
        [(("metadata", "name"), LIVE)],
        "objects named restore-drill-*",
    ),
    (
        "pod-privileged",
        "pods",
        "CREATE",
        [(("spec", "containers", 0, "securityContext"), {"privileged": True})],
        "no privileged container",
    ),
    (
        "pod-privileged-init",
        "pods",
        "CREATE",
        [
            (
                ("spec", "initContainers"),
                [{"name": "init", "image": "busybox", **PRIVILEGED}],
            )
        ],
        "no privileged container",
    ),
    (
        "pod-added-capability",
        "pods",
        "CREATE",
        [
            (
                ("spec", "containers", 1, "securityContext"),
                {"capabilities": {"add": ["SYS_ADMIN"]}},
            )
        ],
        "adds no Linux capability",
    ),
    (
        "pod-label",
        "pods",
        "CREATE",
        [(("metadata", "labels", "app"), "some-app")],
        "no label but run",
    ),
    (
        "pod-seccomp",
        "pods",
        "CREATE",
        [(("spec", "securityContext"), {"seccompProfile": UNCONFINED})],
        "no Unconfined seccomp or AppArmor",
    ),
    (
        "pod-container-seccomp",
        "pods",
        "CREATE",
        [
            (
                ("spec", "containers", 0, "securityContext"),
                {"seccompProfile": UNCONFINED},
            )
        ],
        "no Unconfined seccomp or AppArmor",
    ),
    (
        "pod-apparmor",
        "pods",
        "CREATE",
        [(("spec", "securityContext"), {"appArmorProfile": UNCONFINED})],
        "no Unconfined seccomp or AppArmor",
    ),
    (
        "pod-container-apparmor",
        "pods",
        "CREATE",
        [
            (
                ("spec", "containers", 1, "securityContext"),
                {"appArmorProfile": UNCONFINED},
            )
        ],
        "no Unconfined seccomp or AppArmor",
    ),
    (
        "pod-apparmor-annotation",
        "pods",
        "CREATE",
        [(("metadata", "annotations"), {APPARMOR_ANNOTATION: "unconfined"})],
        "no Unconfined seccomp or AppArmor",
    ),
    (
        "pod-host-network",
        "pods",
        "CREATE",
        [(("spec", "hostNetwork"), True)],
        "shares no host namespace",
    ),
    (
        "pod-host-pid",
        "pods",
        "CREATE",
        [(("spec", "hostPID"), True)],
        "shares no host namespace",
    ),
    (
        "pod-host-ipc",
        "pods",
        "CREATE",
        [(("spec", "hostIPC"), True)],
        "shares no host namespace",
    ),
    (
        "pod-service-account",
        "pods",
        "CREATE",
        [(("spec", "serviceAccountName"), "longhorn-restore-drill")],
        "mounts no token",
    ),
    (
        "pod-token-mounted",
        "pods",
        "CREATE",
        [(("spec", "automountServiceAccountToken"), True)],
        "mounts no token",
    ),
    (
        "pod-token-unset",
        "pods",
        "CREATE",
        [(("spec", "automountServiceAccountToken"), REMOVE)],
        "mounts no token",
    ),
    (
        "pod-host-path",
        "pods",
        "CREATE",
        [(("spec", "volumes", 1), {"name": "scratch", "hostPath": {"path": "/"}})],
        "mounts only emptyDir volumes",
    ),
    (
        "pod-live-claim",
        "pods",
        "CREATE",
        [(("spec", "volumes", 0, "persistentVolumeClaim", "claimName"), LIVE)],
        "mounts only emptyDir volumes",
    ),
    (
        "pod-secret-env",
        "pods",
        "CREATE",
        [
            (
                ("spec", "containers", 0, "env"),
                [
                    {
                        "name": "T",
                        "valueFrom": {"secretKeyRef": {"name": "s", "key": "k"}},
                    }
                ],
            )
        ],
        "reads no Secret",
    ),
    (
        "pod-secret-env-from",
        "pods",
        "CREATE",
        [(("spec", "containers", 1, "envFrom"), [{"secretRef": {"name": "s"}}])],
        "reads no Secret",
    ),
]


def _edited(obj: dict, edits: list[tuple[tuple, object]]) -> dict:
    """A copy of `obj` with each edit applied."""
    changed = copy.deepcopy(obj)
    for path, value in edits:
        *parents, last = path
        target = changed
        for step in parents:
            target = target[step]
        if value is REMOVE:
            del target[last]
        else:
            target[last] = value
    return changed


@pytest.mark.parametrize(
    ("resource", "operation", "edits", "fragment"),
    [pytest.param(*case[1:], id=case[0]) for case in REFUSED],
)
def test_a_write_outside_the_drills_shape_is_refused_by_its_one_rule(
    drill_objects: dict[str, dict],
    resource: str,
    operation: str,
    edits: list[tuple[tuple, object]],
    fragment: str,
) -> None:
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#An admission policy narrows the drill's writes; a test evaluates its CEL
    policy = _policy()
    changed = _edited(drill_objects[resource], edits)
    results = _evaluate(policy, resource, operation, changed)
    refused = [message for message, ok in results.items() if not ok]
    assert len(refused) == 1 and fragment in refused[0], refused
