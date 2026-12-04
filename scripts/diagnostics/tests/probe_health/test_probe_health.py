"""`probe.py health <svc>`: the Docker verdict, the rollout verdict, and the role rollup.

It exits 0 only when the workload is fully rolled out AND nothing restarted in the last 180s.
Both halves matter: readiness flips a Deployment to Available before a bad liveness probe starts
killing it, so a rollout check alone reports green on a crashlooping pod. An unreadable restart
time counts as recent, so the gate fails closed.

The other two thirds of this gate have their own modules: `test_probe_health_resolver.py` for
the deploy-tag-to-workload resolution and the pod selector, `test_probe_health_cronjobs.py` for
the CronJob path. Shared fakes are in `_probe_health_fixtures.py`.

Run: uv run pytest scripts/diagnostics/tests/probe_health/test_probe_health.py
"""

import pytest
from _probe_health_fixtures import NOW, pods

from diagnostics.probe_lib import health, health_docker, health_rollout
from diagnostics.probe_lib import health_kubectl
from diagnostics.probe_lib.health_rollout import Workload, parse_pods
from lib.exit_codes import PROBE_NOT_APPLICABLE


def _inspect(state, restarts=0):
    return [{"State": state, "RestartCount": restarts}]


def test_inspect_argv():
    assert health_docker.inspect_argv("jellyfin") == ["docker", "inspect", "jellyfin"]


def test_health_running_and_healthy_exits_zero():
    data = _inspect(
        {
            "Status": "running",
            "Health": {
                "Status": "healthy",
                "FailingStreak": 0,
                "Log": [{"Output": "ok\n"}],
            },
        }
    )
    text, code = health_docker.format_health(data, "jellyfin")
    assert code == 0
    assert "healthy" in text and "running" in text


def test_health_unhealthy_exits_one_and_shows_streak_and_last_log():
    data = _inspect(
        {
            "Status": "running",
            "Health": {
                "Status": "unhealthy",
                "FailingStreak": 3,
                "Log": [{"Output": "connection refused\n"}],
            },
        }
    )
    text, code = health_docker.format_health(data, "qbittorrent")
    assert code == 1
    assert "unhealthy" in text and "3" in text and "connection refused" in text


def test_health_starting_with_no_failing_probe_exits_zero():
    """The accept half.

    A deploy recreates the container, so the post-deploy gate reads it before its healthcheck
    has completed a probe. `starting` with FailingStreak 0 is no evidence of failure and must
    not produce `VERDICT: unhealthy` on a correct deploy.
    """
    data = _inspect(
        {
            "Status": "running",
            "Health": {"Status": "starting", "FailingStreak": 0, "Log": []},
        }
    )
    text, code = health_docker.format_health(data, "autoheal")
    assert code == 0
    assert "startup window" in text


def test_health_starting_with_a_failing_probe_exits_one():
    """The reject half: a non-zero streak means a probe has actually failed."""
    data = _inspect(
        {
            "Status": "running",
            "Health": {
                "Status": "starting",
                "FailingStreak": 2,
                "Log": [{"Output": "connection refused\n"}],
            },
        }
    )
    text, code = health_docker.format_health(data, "autoheal")
    assert code == 1
    assert "startup window" not in text


def test_health_no_healthcheck_running_exits_zero():
    text, code = health_docker.format_health(_inspect({"Status": "running"}), "valheim")
    assert code == 0
    assert "no healthcheck" in text


def test_health_exited_exits_one():
    text, code = health_docker.format_health(_inspect({"Status": "exited"}), "valheim")
    assert code == 1
    assert "exited" in text


def test_health_absent_and_undeclared_is_clean():
    """An undeclared name is a block tag or a typo — the one absence the notifier may skip."""
    text, code = health_docker.format_health([], "nope", declared=False)
    assert code == PROBE_NOT_APPLICABLE
    assert "not a declared service on any host" in text


def test_health_absent_but_declared_is_flagged():
    """The reject half.

    A service daniel-pi's inventory declares, with no container on the host, is a deploy that did
    not create it, and must not share the undeclared case's "not found (not created" message,
    which the notifier skips.
    """
    text, code = health_docker.format_health([], "wg-easy", declared=True)
    assert code == 1
    assert "MISSING" in text
    assert "not a declared service on any host" not in text


def test_declared_on_pi_reads_the_pis_compose_services():
    assert health_docker.declared_on_pi("wg-easy") is True
    assert health_docker.declared_on_pi("definitely-not-a-service") is False


def _pi_inventory(tmp_path, text):
    path = tmp_path / "daniel-pi.yml"
    path.write_text(text)
    return path


def test_declared_on_pi_reads_compose_services_alone(tmp_path):
    """ACCEPT: a `compose_services` name is declared, and a `containers_list` name is not."""
    path = _pi_inventory(
        tmp_path,
        "containers_list:\n  - name: autoheal\ncompose_services:\n  - name: alloy\n",
    )
    assert health_docker.declared_on_pi("alloy", path) is True
    assert health_docker.declared_on_pi("autoheal", path) is False
    assert health_docker.declared_on_pi("wg-easy", path) is False


def test_declared_on_pi_raises_when_compose_services_is_missing(tmp_path):
    """REJECT: a file without `compose_services` is not read as a list that omits the name."""
    path = _pi_inventory(tmp_path, "containers_list:\n  - name: alloy\n")
    with pytest.raises(ValueError, match="compose_services"):
        health_docker.declared_on_pi("alloy", path)


def test_declared_on_pi_fails_closed_on_an_unreadable_inventory(tmp_path):
    """Fail closed: an unreadable inventory must not turn a missing container into a skip."""
    assert health_docker.declared_on_pi("wg-easy", tmp_path / "gone.yml") is True


def _deploy(generation=1, observed=1, replicas=1, updated=1, ready=1, available=1):
    return Workload.from_item(
        {
            "metadata": {"generation": generation},
            "spec": {"replicas": replicas},
            "status": {
                "observedGeneration": observed,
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


def test_k8s_health_rolled_out_and_quiet_exits_zero():
    text, code = health_rollout.format_k8s_health(
        _deploy(), parse_pods(pods(("app", 0, None))), "freshrss", NOW
    )
    assert code == 0
    assert "1/1 ready" in text


def test_k8s_health_missing_deployment_exits_one():
    text, code = health_rollout.format_k8s_health(None, [], "nope", NOW)
    assert code == 1
    assert "no Deployment" in text


def test_k8s_health_stale_generation_exits_one():
    """The controller has not observed the spec change yet, so the OLD pod is what is ready."""
    text, code = health_rollout.format_k8s_health(
        _deploy(generation=5, observed=4),
        parse_pods(pods(("app", 0, None))),
        "freshrss",
        NOW,
    )
    assert code == 1
    assert "not observed yet" in text


def test_k8s_health_incomplete_rollout_exits_one():
    text, code = health_rollout.format_k8s_health(
        _deploy(replicas=2, updated=1, ready=1, available=1),
        parse_pods(pods(("app", 0, None))),
        "freshrss",
        NOW,
    )
    assert code == 1
    assert "rollout incomplete" in text


def test_k8s_health_recent_restart_exits_one_despite_being_ready():
    """A recent restart exits 1 despite being Ready (a crashlooping kube-state-metrics).

    A bad liveness probe passes READINESS, flips the Deployment to Available, and only then starts
    getting killed. Every readiness-derived field reads healthy while the pod crashloops.
    """
    just_now = "2026-08-16T11:59:30Z"
    text, code = health_rollout.format_k8s_health(
        _deploy(), parse_pods(pods(("app", 3, just_now))), "kube-state-metrics", NOW
    )
    assert code == 1
    assert "RECENT RESTART" in text and "30s ago" in text


def test_k8s_health_old_restart_does_not_fail():
    """A pod that restarted last week and has been up since is healthy — restartCount alone
    would fail it forever."""
    last_week = "2026-08-09T12:00:00Z"
    text, code = health_rollout.format_k8s_health(
        _deploy(), parse_pods(pods(("app", 3, last_week))), "freshrss", NOW
    )
    assert code == 0
    assert "restarts=3" in text


def test_k8s_health_unparseable_restart_timestamp_does_not_fail_open():
    """An unreadable finishedAt must count as RECENT, not as 'long ago'.

    Treating unknown as old is the one direction a gate must never fail. Reachable whenever
    kubectl's timestamp format shifts — a stamp with no UTC offset, for instance, parses as None.
    """
    assert health_rollout.seconds_since("not-a-timestamp", NOW) is None
    assert health_rollout.seconds_since(None, NOW) is None

    text, code = health_rollout.format_k8s_health(
        _deploy(), parse_pods(pods(("app", 1, "2026-08-16T11:59:30"))), "freshrss", NOW
    )
    assert code == 1
    assert "unreadable time" in text


def test_k8s_health_restart_with_no_laststate_fails_closed():
    """restartCount > 0 with no terminated state is still an unexplained restart."""
    text, code = health_rollout.format_k8s_health(
        _deploy(), parse_pods(pods(("app", 2, None))), "freshrss", NOW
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


def _daemonset(generation=1, observed=1, desired=2, updated=2, ready=2, available=2):
    return Workload.from_item(
        {
            "kind": "DaemonSet",
            "metadata": {"generation": generation},
            "status": {
                "observedGeneration": observed,
                "desiredNumberScheduled": desired,
                "updatedNumberScheduled": updated,
                "numberReady": ready,
                "numberAvailable": available,
            },
        }
    )


def test_k8s_health_reads_a_daemonset():
    """Six workloads here are DaemonSets — alloy, node-exporter, the crowdsec node agent.

    They carry the same four numbers under different status field names.
    """
    text, code = health_rollout.format_k8s_health(
        _daemonset(), parse_pods(pods(("app", 0, None))), "alloy", NOW
    )
    assert code == 0
    assert "2/2 ready" in text


def test_k8s_health_daemonset_missing_a_node_exits_one():
    """Scheduled on 2 nodes, ready on 1 — a Deployment's readyReplicas would read 0 here, so
    the field mapping has to be per-kind rather than a shared default."""
    text, code = health_rollout.format_k8s_health(
        _daemonset(ready=1, available=1),
        parse_pods(pods(("app", 0, None))),
        "alloy",
        NOW,
    )
    assert code == 1
    assert "rollout incomplete" in text


def test_k8s_health_args_can_ask_for_a_daemonset():
    assert "daemonset" in health_kubectl.k8s_deploy_args(
        "alloy", "homelab", kind="daemonset"
    )


def test_k8s_health_args_target_the_named_namespace():
    assert health_kubectl.k8s_deploy_args("freshrss", "homelab")[:2] == [
        "-n",
        "homelab",
    ]
    assert "app=freshrss" in health_kubectl.k8s_pods_args("freshrss", "homelab")


def _module_imports(source):
    """Every module a Python source imports, whatever the import form."""
    import ast

    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
    return names


def test_health_kubectl_imports_nothing_so_its_argv_shapes_need_no_cluster():
    """health_kubectl.py's docstring promises it imports no sibling and runs no command.

    That promise is why the ClusterIP pair stays in health_docker.py — the `# DECIDED:` marker
    above `k8s_service_ip_args` cites this test. A docstring nobody enforces rots into a comment
    the first time someone moves a subprocess call in here, so assert it.
    """
    from pathlib import Path

    assert _module_imports(Path(health_kubectl.__file__).read_text()) == set()
    # Non-vacuity: an empty or renamed module would also import nothing.
    assert {
        "WORKLOAD_KINDS",
        "k8s_deploy_args",
        "k8s_pods_args",
    } <= set(vars(health_kubectl))


def test_the_import_census_sees_a_module_that_reaches_for_a_sibling():
    """The rejecting half: the guard above is only meaningful if it can go red."""
    assert _module_imports("from diagnostics.probe_lib import core\n") == {
        "diagnostics.probe_lib"
    }
    assert _module_imports("import subprocess\n") == {"subprocess"}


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


def test_role_health_prints_a_row_only_for_the_failed_workload():
    """A healthy workload is in the count, not a row of its own."""
    text, code = health.format_role_health(
        "observability",
        [
            _target("observability", "Deployment", "grafana", _deploy(), pods()),
            _target("observability", "Deployment", "loki", None, None),
        ],
        NOW,
    )
    assert code == 1
    assert "observability/loki: MISSING" in text
    assert "observability/grafana" not in text


def test_role_health_absent_workload_is_flagged():
    """The safety-critical half.

    The role's manifests declare grafana; the cluster does not have it. That is a failed deploy, and
    it must NOT read as a skip.
    """
    text, code = health.format_role_health(
        "observability",
        [
            _target("observability", "Deployment", "grafana", None),
            _target("observability", "Deployment", "loki", _deploy(), pods()),
        ],
        NOW,
    )
    assert code == 1
    assert "MISSING" in text
    assert text.splitlines()[0].startswith(
        "observability: 1 of 2 workloads FAILED the gate"
    )


def test_role_health_unhealthy_sibling_is_flagged():
    """A workload the tag is NOT named after still fails the role.

    karakeep-time-tagger crashlooping behind a healthy `karakeep` was invisible before the
    resolution step.
    """
    text, code = health.format_role_health(
        "karakeep",
        [
            _target("homelab", "Deployment", "karakeep", _deploy(), pods()),
            _target(
                "homelab",
                "Deployment",
                "karakeep-time-tagger",
                _deploy(ready=0, available=0),
                pods(),
            ),
        ],
        NOW,
    )
    assert code == 1
    assert "karakeep-time-tagger" in text.splitlines()[0]


def test_role_health_verdict_rides_the_first_line():
    """deploy_detach_notify reads `splitlines()[0]`, so a failure buried in the per-workload
    detail would be reported as the summary line's verdict instead."""
    text, _ = health.format_role_health(
        "scrutiny",
        [
            _target("homelab", "Deployment", "scrutiny-web", None),
            _target("homelab", "Deployment", "scrutiny-influxdb", _deploy(), pods()),
        ],
        NOW,
    )
    assert "FAILED" in text.splitlines()[0]


def test_seconds_since_rejects_a_stamp_with_no_offset():
    assert health_rollout.seconds_since("2026-08-16", NOW) is None
    assert health_rollout.seconds_since("2026-08-16T11:59:30", NOW) is None
