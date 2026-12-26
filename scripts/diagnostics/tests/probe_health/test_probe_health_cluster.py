"""`probe.py health --cluster`: the gate must be about the cluster it says it is.

Run after a `-e target=daniel-stage` deploy on daniel-box, a gate that read whatever the local
kubectl served would read PRODUCTION and exit 0: a healthy verdict about a cluster the deploy
never touched. That is worse than no gate: an inert check reports nothing, this one reported a
pass about the wrong subject.

The identity check itself lives in `lib.kubectl` and is tested there
(`scripts/lib/tests/k8s/test_kubectl.py`). What stays here is the gate's own use of it: the
refusal comes first and is one line, and it is a failure rather than a skip when
`deploy_lib/detach_notify.py` reads it.

Run: uv run pytest scripts/diagnostics/tests/probe_health/test_probe_health_cluster.py
"""

from lib.exit_codes import PROBE_NOT_APPLICABLE, PROBE_UNREADABLE

from diagnostics.probe_lib import health
from _probe_health_fixtures import current_checkout, fake_kubectl


def test_run_health_refuses_before_it_gates_anything(capsys):
    """The refusal comes first, so no kubectl runs and no workload is read.

    `served=` hands the gate an already-known cluster identity, which is what lets this assert
    the ordering without a cluster and without patching: a run that reached the gate would
    have to talk to kubectl, and the test host has none.
    """
    assert (
        health.run_health("authelia", cluster="stage", served="prod")
        == PROBE_UNREADABLE
    )
    assert "not stage" in capsys.readouterr().err


def _guessed(tmp_path, answer):
    """run_health on a tag no k8s role declares, so the tag itself is the guessed name."""
    return health.run_health(
        "no-such-role",
        cluster="prod",
        served="prod",
        tools=fake_kubectl(answer),
        roles_dir=tmp_path,
        stale_reason=current_checkout,
    )


def _serving(kind, workload):
    """Answers a read of `kind` with `workload`, a pod read with none, the rest with NotFound."""
    return lambda args: {kind: workload, "pods": {"items": []}}.get(args[3])


def test_a_guessed_name_with_no_workload_exits_the_skip_code(tmp_path, capsys):
    assert _guessed(tmp_path, lambda args: None) == PROBE_NOT_APPLICABLE
    assert "no Deployment or DaemonSet" in capsys.readouterr().out


def test_a_guessed_name_whose_workload_is_unhealthy_fails(tmp_path, capsys):
    """The reject half: a guessed workload that exists is graded, never skipped."""
    stuck = {
        "metadata": {"generation": 2},
        "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "x"}}},
        "status": {"observedGeneration": 1, "readyReplicas": 0},
    }
    assert _guessed(tmp_path, _serving("deploy", stuck)) == 1


def test_a_name_that_is_no_deployment_is_looked_up_as_a_daemonset(tmp_path):
    counts = ("desiredNumberScheduled", "updatedNumberScheduled")
    speaker = {
        "kind": "DaemonSet",
        "status": dict.fromkeys((*counts, "numberReady", "numberAvailable"), 2),
    }
    assert _guessed(tmp_path, _serving("daemonset", speaker)) == 0
