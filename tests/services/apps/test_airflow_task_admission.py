"""The task pod policy admits every pod the DAGs ask for, and names each other shape.

The pods are the rendered template with each task's `executor_config` merged in as the executor
merges it. The DAG files are the real ones, imported with recording stand-ins for the Airflow
and Kubernetes packages, which only the image holds. `tests/_admission_cel.py` evaluates the CEL.

Run: uv run pytest tests/services/apps/test_airflow_task_admission.py
"""

import copy
import importlib
import re
import sys
from collections.abc import Callable, Iterator
from unittest.mock import MagicMock

import pytest
from _admission_cel import verdicts
from _k8s_render import rendered_role_docs
from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES
from renderer.renderer_lib.images import GHCR

DAGS = K8S_ROLES / "airflow" / "files" / "dags"
SCHEDULER = "system:serviceaccount:homelab:airflow-scheduler"


def _doc(kind: str, name: str) -> dict:
    (doc,) = [
        doc
        for _, _, doc in rendered_role_docs("airflow")
        if doc["kind"] == kind and doc["metadata"]["name"] == name
    ]
    return doc


def _template() -> dict:
    text = _doc("ConfigMap", "airflow-pod-template")["data"]["pod-template.yaml"]
    return as_object(yaml_fast.safe_load(text), "pod-template.yaml")


def _camel(name: str) -> str:
    return re.sub(r"_(\w)", lambda match: match.group(1).upper(), name)


class _Models:
    """Stands in for `kubernetes.client.models`: each `V1*` call returns its manifest dict."""

    def __getattr__(self, _name: str) -> Callable[..., dict]:
        return lambda **fields: {
            _camel(key): value for key, value in fields.items() if value is not None
        }


@pytest.fixture(scope="module")
def overrides() -> Iterator[dict[str, list[dict]]]:
    """Each DAG file's name mapped to the `pod_override` of every task it declares."""
    recorded: dict[str, list[dict]] = {}

    def task(function=None, *, executor_config=None, **_options):
        if function is None:
            recorded[current].append((executor_config or {}).get("pod_override", {}))
            return lambda _function: MagicMock()
        recorded[current].append({})
        return MagicMock()

    sdk = MagicMock(task=task, dag=lambda **_options: lambda function: function)
    client = MagicMock(models=_Models())
    stubs = {
        "airflow": MagicMock(sdk=sdk),
        "airflow.sdk": sdk,
        "airflow.sdk.exceptions": MagicMock(),
        "airflow.timetables": MagicMock(),
        "airflow.timetables.interval": MagicMock(),
        "airflow.providers": MagicMock(),
        "airflow.providers.postgres": MagicMock(),
        "airflow.providers.postgres.hooks": MagicMock(),
        "airflow.providers.postgres.hooks.postgres": MagicMock(),
        "kubernetes": MagicMock(client=client),
        "kubernetes.client": client,
    }
    before = set(sys.modules)
    with pytest.MonkeyPatch.context() as patch:
        for name, stub in stubs.items():
            patch.setitem(sys.modules, name, stub)
        patch.syspath_prepend(str(DAGS))
        patch.setenv("SPORTS_IMAGE", f"{GHCR}/sports:sha-abc")
        for path in sorted(DAGS.glob("*.py")):
            current = path.stem
            recorded[current] = []
            importlib.import_module(current)
        yield recorded
    for name in set(sys.modules) - before:
        if name in recorded or name.split(".")[0] == "homelab_warehouse":
            del sys.modules[name]


def _merged(override: dict) -> dict:
    """The template with `override` on top: env lists join, and any other field replaces."""
    pod = _template()
    spec = copy.deepcopy(override.get("spec", {}))
    (base,) = pod["spec"]["containers"]
    for container in spec.pop("containers", []):
        env = base["env"] + container.pop("env", [])
        base.update(container, env=env)
    pod["spec"].update(spec)
    return pod


def _refused(operation: str, pod: dict | None, old: dict | None) -> list[str]:
    request = {"operation": operation, "userInfo": {"username": SCHEDULER}}
    policy = _doc("ValidatingAdmissionPolicy", "airflow-task-pods")
    results = verdicts(policy, request, pod, old)
    assert results, "the scheduler's ServiceAccount did not meet the match condition"
    return [message for message, ok in results.items() if not ok]


def test_every_pod_a_dag_asks_for_is_admitted(overrides: dict[str, list[dict]]) -> None:
    # fact: k8s/roles/airflow/CLAUDE.md#A policy describes the one pod shape the scheduler writes
    assert {"ha_daily_rollup", "sports_dbt", "nfl_pbp"} <= overrides.keys()
    assert all(overrides.values()), overrides
    for dag, tasks in overrides.items():
        for override in tasks:
            pod = _merged(override)
            for operation, new, old in (
                ("CREATE", pod, None),
                ("UPDATE", pod, pod),
                ("DELETE", None, pod),
            ):
                assert _refused(operation, new, old) == [], (dag, operation)


def test_the_binding_refuses_what_the_policy_names() -> None:
    # fact: k8s/roles/airflow/CLAUDE.md#A policy describes the one pod shape the scheduler writes
    binding = _doc("ValidatingAdmissionPolicyBinding", "airflow-task-pods")

    assert binding["spec"] == {
        "policyName": "airflow-task-pods",
        "validationActions": ["Deny"],
    }


def test_only_the_home_assistant_load_reads_its_token(
    overrides: dict[str, list[dict]],
) -> None:
    holders = [
        dag
        for dag, tasks in overrides.items()
        for override in tasks
        if any(
            entry.get("valueFrom", {}).get("secretKeyRef", {}).get("key") == "HA_TOKEN"
            for entry in _merged(override)["spec"]["containers"][0]["env"]
        )
    ]

    assert holders == ["ha_daily_rollup"]


def test_the_scheduler_cannot_relabel_a_pod_in_either_direction() -> None:
    # fact: k8s/roles/airflow/CLAUDE.md#A policy describes the one pod shape the scheduler writes
    task, other = _template(), _template()
    other["metadata"]["labels"]["app"] = "authelia"
    unlabelled = _template()
    del unlabelled["metadata"]["labels"]
    label = ["the Airflow scheduler writes only pods labelled app: airflow-task"]

    assert _refused("UPDATE", task, other) == label
    assert _refused("UPDATE", other, task) == label
    assert _refused("DELETE", None, other) == label
    assert _refused("CREATE", unlabelled, None) == label


def _secret_env(name: str, key: str) -> dict:
    ref = {"secretKeyRef": {"name": name, "key": key}}
    return {"env": [{"name": "T", "valueFrom": ref}]}


PROJECTED = {"name": "t", "projected": {"sources": [{"secret": {"name": "s"}}]}}
HOST_PATH = {"name": "t", "hostPath": {"path": "/"}}

# (id, the pod spec fields that change, a fragment of the one message that names the pod).
OTHER_PODS = [
    ("root", {"securityContext": {"runAsUser": 0}}, "unprivileged"),
    ("host-network", {"hostNetwork": True}, "host namespace"),
    ("host-pid", {"hostPID": True}, "host namespace"),
    ("host-ipc", {"hostIPC": True}, "host namespace"),
    ("account", {"serviceAccountName": "airflow-scheduler"}, "mounts no token"),
    ("token", {"automountServiceAccountToken": True}, "mounts no token"),
    ("projected-secret", {"volumes": [PROJECTED]}, "emptyDir"),
    ("host-path", {"volumes": [HOST_PATH]}, "emptyDir"),
]
# (id, the container fields that change, its securityContext fields that change, a fragment).
OTHER_CONTAINERS = [
    ("image", {"image": "docker.io/library/busybox"}, {}, "sports images"),
    ("privileged", {}, {"privileged": True}, "unprivileged"),
    ("escalation", {}, {"allowPrivilegeEscalation": True}, "unprivileged"),
    ("root", {}, {"runAsNonRoot": False}, "unprivileged"),
    ("capability", {}, {"capabilities": {"add": ["SYS_ADMIN"]}}, "capability"),
    ("other-secret", _secret_env("authelia", "HA_TOKEN"), {}, "Secret keys"),
    (
        "other-key",
        _secret_env("airflow", "AIRFLOW__API_AUTH__JWT_SECRET"),
        {},
        "Secret keys",
    ),
    ("env-from", {"envFrom": [{"secretRef": {"name": "airflow"}}]}, {}, "Secret keys"),
]


def _assert_one_rule_names(pod: dict, fragment: str) -> None:
    for operation, old in (("CREATE", None), ("UPDATE", _template())):
        (message,) = _refused(operation, pod, old)
        assert fragment in message


@pytest.mark.parametrize(
    ("fields", "fragment"),
    [pytest.param(*case[1:], id=case[0]) for case in OTHER_PODS],
)
def test_a_pod_of_another_shape_fails_its_one_rule(fields: dict, fragment: str) -> None:
    # fact: k8s/roles/airflow/CLAUDE.md#A policy describes the one pod shape the scheduler writes
    pod = _template()
    pod["spec"].update(fields)

    _assert_one_rule_names(pod, fragment)


@pytest.mark.parametrize("slot", ["containers", "initContainers"])
@pytest.mark.parametrize(
    ("fields", "security", "fragment"),
    [pytest.param(*case[1:], id=case[0]) for case in OTHER_CONTAINERS],
)
def test_a_container_of_another_shape_fails_its_one_rule(
    fields: dict, security: dict, fragment: str, slot: str
) -> None:
    # fact: k8s/roles/airflow/CLAUDE.md#A policy describes the one pod shape the scheduler writes
    pod = _template()
    (base,) = pod["spec"]["containers"]
    context = {**base["securityContext"], **security}
    pod["spec"][slot] = [{**base, **fields, "securityContext": context}]

    _assert_one_rule_names(pod, fragment)
