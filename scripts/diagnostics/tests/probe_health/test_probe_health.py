"""`probe.py health <svc>`: the rollout verdict and the role rollup.

It exits 0 only when the workload is fully rolled out AND nothing restarted in the last 180s.
Both halves matter: readiness flips a Deployment to Available before a bad liveness probe starts
killing it, so a rollout check alone reports green on a crashlooping pod. An unreadable restart
time counts as recent, so the gate fails closed.

The deploy-tag-to-workload resolution and the pod selector are in
`test_probe_health_resolver.py`, and the CronJob path is in the `test_probe_health_cronjob_*.py`
modules.

Run: uv run pytest scripts/diagnostics/tests/probe_health/test_probe_health.py
"""

import pytest

from _probe_health_fixtures import NOW, pods

from lib.exit_codes import PROBE_FAILED, PROBE_ROLLING
from diagnostics.probe_lib import health, health_rollout
from diagnostics.probe_lib import health_kubectl
from diagnostics.probe_lib.health_rollout import Workload, parse_pods


def _deploy(
    generation=1,
    observed=1,
    replicas=1,
    updated=1,
    ready=1,
    available=1,
    status_replicas=0,
):
    return Workload.from_item(
        {
            "metadata": {"generation": generation},
            "spec": {"replicas": replicas},
            "status": {
                "observedGeneration": observed,
                "replicas": status_replicas,
                "updatedReplicas": updated,
                "readyReplicas": ready,
                "availableReplicas": available,
            },
        }
    )


def test_a_workload_document_missing_every_field_reads_one_desired_and_zero_counts():
    """An absent `spec.replicas` is the API's default of 1, and every absent count reads 0."""
    w = Workload.from_item({})
    assert (w.desired, w.updated, w.ready, w.available, w.replicas) == (1, 0, 0, 0, 0)
    assert (w.generation, w.observed_generation, w.pod_selector) == (0, 0, "")


def test_k8s_health_stale_generation_reads_as_rolling():
    """The controller has not observed the spec change yet, so the OLD pod is what is ready."""
    text, code = health_rollout.format_k8s_health(
        _deploy(generation=5, observed=4),
        parse_pods(pods(("app", 0, None))),
        "freshrss",
        NOW,
    )
    assert code == PROBE_ROLLING
    assert "not observed yet" in text


def _daemonset(ready=2):
    return Workload.from_item(
        {
            "kind": "DaemonSet",
            "status": {
                "desiredNumberScheduled": 2,
                "updatedNumberScheduled": 2,
                "numberReady": ready,
                "numberAvailable": ready,
            },
        }
    )


@pytest.mark.parametrize(
    "workload",
    [
        _deploy(replicas=2, updated=1, ready=2, available=2),
        _deploy(replicas=2, updated=2, ready=1, available=2),
        _deploy(replicas=2, updated=2, ready=2, available=1),
        _daemonset(ready=1),
    ],
    ids=["updated-short", "ready-short", "available-short", "daemonset-misses-a-node"],
)
def test_k8s_health_incomplete_rollout_reads_as_rolling(workload):
    text, code = health_rollout.format_k8s_health(
        workload, parse_pods(pods(("app", 0, None))), "freshrss", NOW
    )
    assert code == PROBE_ROLLING
    assert "rollout incomplete" in text


def test_k8s_health_incomplete_rollout_with_a_recent_restart_is_a_failure():
    """A container that crashes during its rollout is not a rollout that only needs time."""
    text, code = health_rollout.format_k8s_health(
        _deploy(ready=0, available=0),
        parse_pods(pods(("app", 2, "2026-08-16T11:59:00Z"))),
        "freshrss",
        NOW,
    )
    assert code == PROBE_FAILED
    assert "rollout incomplete" in text and "RECENT RESTART" in text


def test_k8s_health_surge_fixture_pair_splits_on_status_replicas():
    """An old ReplicaSet that still serves shows only in status.replicas (#4563).

    With maxSurge >= 1 and maxUnavailable 0, karakeep-chrome's old pod supplied the ready and
    available counts and its new pod the updated count, so all three equalled spec.replicas.
    """
    red, green = (
        health_rollout.format_k8s_health(
            _deploy(status_replicas=serving),
            parse_pods(pods(("app", 0, None))),
            "karakeep-chrome",
            NOW,
        )[1]
        for serving in (2, 1)
    )
    assert (red, green) == (PROBE_ROLLING, 0)


def test_k8s_health_old_restart_does_not_fail():
    """A pod that restarted last week and has been up since is healthy — restartCount alone
    would fail it forever."""
    last_week = "2026-08-09T12:00:00Z"
    text, code = health_rollout.format_k8s_health(
        _deploy(), parse_pods(pods(("app", 3, last_week))), "freshrss", NOW
    )
    assert code == 0
    assert "restarts=3" in text


@pytest.mark.parametrize(
    "finished_at",
    ["2026-08-16T11:59:30", None],
    ids=["no-utc-offset", "no-exit-record-and-no-running-start"],
)
def test_k8s_health_unparseable_restart_timestamp_does_not_fail_open(finished_at):
    """An unreadable restart time must count as RECENT, not as 'long ago'.

    Treating unknown as old is the one direction a gate must never fail.
    """
    text, code = health_rollout.format_k8s_health(
        _deploy(), parse_pods(pods(("app", 1, finished_at))), "freshrss", NOW
    )
    assert code == 1
    assert "unreadable time" in text


def test_k8s_health_checks_every_container_in_the_pod():
    """A sidecar crashlooping while the main container is fine still fails the gate."""
    just_now = "2026-08-16T11:59:00Z"
    text, code = health_rollout.format_k8s_health(
        _deploy(),
        parse_pods(pods(("app", 0, None), ("sidecar", 9, just_now))),
        "n8n",
        NOW,
    )
    assert code == 1
    assert "sidecar" in text


def _with_init_container(doc, name, restart_policy, count, finished):
    """`doc` with one init container added to its pod's spec and status."""
    (pod,) = doc["items"]
    spec = {
        "name": name,
        **({"restartPolicy": restart_policy} if restart_policy else {}),
    }
    pod["spec"] = {"initContainers": [spec]}
    pod["status"]["initContainerStatuses"] = [
        {
            "name": name,
            "restartCount": count,
            "lastState": {"terminated": {"finishedAt": finished}},
        }
    ]
    return doc


def test_k8s_health_counts_a_native_sidecars_restart():
    """A native sidecar reports under initContainerStatuses, and its restart fails the gate."""
    doc = _with_init_container(
        pods(("ghcr-mirror", 0, None)),
        "ghcr-resume",
        "Always",
        2,
        "2026-08-16T11:59:30Z",
    )
    text, code = health_rollout.format_k8s_health(
        _deploy(), parse_pods(doc), "registry", NOW
    )
    assert code == 1
    assert "restarts=2" in text and "svc-abc/ghcr-resume restarted 30s ago" in text


def test_k8s_health_ignores_a_plain_init_containers_retries():
    """A plain init container's restarts are retries before the pod started, not a crash."""
    doc = _with_init_container(
        pods(("app", 0, None)), "wait-for-db", None, 2, "2026-08-16T11:59:30Z"
    )
    text, code = health_rollout.format_k8s_health(
        _deploy(), parse_pods(doc), "n8n", NOW
    )
    assert code == 0, text
    assert "restarts=0" in text


def test_k8s_health_reads_a_daemonset():
    """Several workloads here are DaemonSets, alloy and node-exporter among them.

    They carry the same four numbers under different status field names.
    """
    text, code = health_rollout.format_k8s_health(
        _daemonset(), parse_pods(pods(("app", 0, None))), "alloy", NOW
    )
    assert code == 0
    assert "2/2 ready" in text


def test_k8s_health_args_target_the_named_namespace():
    assert health_kubectl.k8s_deploy_args("freshrss", "homelab")[:2] == [
        "-n",
        "homelab",
    ]
    assert "app=freshrss" in health_kubectl.k8s_pods_args("freshrss", "homelab")


def _target(namespace, kind, name, workload, pods_doc=None):
    """One entry of `format_role_health`'s `checked` list.

    `pods_doc`, not `pods`: the parameter would otherwise shadow the `pods()` fixture this
    module imports, and every call site passes `pods()` for it.
    """
    return (namespace, kind, name, workload, parse_pods(pods_doc))


def test_role_health_all_present_is_clean():
    text, code = health.format_role_health(
        "observability",
        [
            _target("observability", "Deployment", "grafana", _deploy(), pods()),
            _target("observability", "Deployment", "loki", _deploy(), pods()),
        ],
        NOW,
    )
    assert (code, text) == (0, "observability: all 2 workloads healthy")


def test_role_health_names_a_workload_at_zero_replicas_and_still_passes():
    parked = _deploy(replicas=0, updated=0, ready=0, available=0)
    text, code = health.format_role_health(
        "valheim",
        [
            _target("homelab", "Deployment", "valheim", parked),
            _target("homelab", "Deployment", "valheim-stats", _deploy(), pods()),
        ],
        NOW,
    )
    assert code == 0
    assert text == (
        "valheim: all 2 workloads healthy; 1 at 0 replicas: homelab/valheim"
    )


def test_role_health_absent_workload_is_flagged():
    """The safety-critical half.

    The role's manifests declare grafana; the cluster does not have it. That is a failed deploy, and
    it must NOT read as a skip.
    """
    text, code = health.format_role_health(
        "observability",
        [
            _target("observability", "Deployment", "grafana", None),
            _target("observability", "Deployment", "loki", _deploy(ready=0), pods()),
        ],
        NOW,
    )
    assert code == PROBE_FAILED
    assert "MISSING" in text
    assert text.splitlines()[0].startswith(
        "observability: 2 of 2 workloads FAILED the gate"
    )


def test_role_health_unhealthy_sibling_is_flagged():
    """A workload the tag is NOT named after still fails the role.

    karakeep-meilisearch crashlooping behind a healthy `karakeep` was invisible before the
    resolution step.
    """
    text, code = health.format_role_health(
        "karakeep",
        [
            _target("homelab", "Deployment", "karakeep", _deploy(), pods()),
            _target(
                "homelab",
                "Deployment",
                "karakeep-meilisearch",
                _deploy(ready=0, available=0),
                pods(),
            ),
        ],
        NOW,
    )
    assert code == PROBE_ROLLING
    assert "karakeep-meilisearch" in text.splitlines()[0]
