"""`probe.py health <tag>` for a CronJob-only role: the Job-based verdict.

A role such as configarr declares no Deployment/DaemonSet/StatefulSet, only a CronJob. Without
this path, `probe.py health` would report "declares no rollout-checkable workload" for it, which
deploy_lib/detach_notify.py turns into a `skipped` verdict rather than a checked one.

The census that pins which roles are on this path is in `test_probe_health_resolver.py`, beside
the full-tree render it reads.

Run: uv run pytest scripts/diagnostics/tests/probe_health/test_probe_health_cronjobs.py
"""

from _probe_health_fixtures import NOW, pods

from diagnostics.probe_lib import health_cronjob


def _cronjob(schedule="30 4 * * *"):
    return {"spec": {"schedule": schedule}}


def _job_doc(name, created, succeeded=0, failed=0):
    return {
        "metadata": {"name": name, "creationTimestamp": created},
        "status": {"succeeded": succeeded, "failed": failed},
    }


def _jobs_doc(cronjob_name, *jobs):
    """jobs: (name, created, succeeded, failed) tuples, each owned by `cronjob_name`."""
    return {
        "items": [
            {
                "metadata": {
                    "name": name,
                    "creationTimestamp": created,
                    "ownerReferences": [
                        {"kind": "CronJob", "name": cronjob_name, "controller": True}
                    ],
                },
                "status": {"succeeded": succeeded, "failed": failed},
            }
            for name, created, succeeded, failed in jobs
        ]
    }


def test_latest_owned_job_ignores_a_different_cronjobs_job():
    jobs = _jobs_doc("other", ("other-deploy-gate", "2026-08-16T11:00:00Z", 1, 0))
    assert health_cronjob.latest_owned_job(jobs, "configarr") is None


def test_latest_owned_job_ignores_a_non_controller_owner_reference():
    """A Job merely referencing the CronJob without `controller: true` is not one it created --
    `kubectl create job --from=cronjob` always sets `controller: true` (verified live
    2026-08-21)."""
    jobs = {
        "items": [
            {
                "metadata": {
                    "name": "unrelated",
                    "creationTimestamp": "2026-08-16T11:00:00Z",
                    "ownerReferences": [
                        {"kind": "CronJob", "name": "configarr", "controller": False}
                    ],
                },
                "status": {},
            }
        ]
    }
    assert health_cronjob.latest_owned_job(jobs, "configarr") is None


def test_schedule_interval_daily():
    assert health_cronjob._schedule_interval_seconds("30 4 * * *") == 86400
    assert health_cronjob._schedule_interval_seconds("10 2,4 * * *") == 86400


def test_schedule_interval_weekly():
    assert health_cronjob._schedule_interval_seconds("30 4 * * 0") == 7 * 86400


def test_cronjob_health_still_running_fails():
    job = _job_doc("configarr-deploy-gate", "2026-08-16T11:59:00Z")
    text, code = health_cronjob.format_cronjob_health(
        "homelab/configarr", _cronjob(), job, None, "2026-08-16T10:00:00Z", NOW
    )
    assert code == 1
    assert "has not finished" in text


def test_cronjob_health_restart_in_the_jobs_pod_fails():
    job = _job_doc("configarr-deploy-gate", "2026-08-16T11:00:00Z", succeeded=1)
    text, code = health_cronjob.format_cronjob_health(
        "homelab/configarr",
        _cronjob(),
        job,
        pods(("configarr", 1, None)),
        "2026-08-16T10:00:00Z",
        NOW,
    )
    assert code == 1
    assert "restarted" in text


def test_cronjob_health_stale_and_overdue_fails():
    job = _job_doc("configarr-29000000", "2026-08-13T04:30:00Z", succeeded=1)
    text, code = health_cronjob.format_cronjob_health(
        "homelab/configarr",
        _cronjob("30 4 * * *"),
        job,
        pods(("configarr", 0, None)),
        "2026-08-16T09:00:00Z",
        NOW,
    )
    assert code == 1
    assert "overdue" in text


def test_cronjob_health_stale_with_unrecognised_schedule_fails_closed():
    job = _job_doc("configarr-29000000", "2026-08-16T04:30:00Z", succeeded=1)
    text, code = health_cronjob.format_cronjob_health(
        "homelab/configarr",
        _cronjob("*/15 * * * *"),
        job,
        pods(("configarr", 0, None)),
        "2026-08-16T09:00:00Z",
        NOW,
    )
    assert code == 1
    assert "failing closed" in text


def test_cronjob_health_unreadable_job_creation_time_fails_closed():
    job = {
        "metadata": {"name": "configarr-deploy-gate", "creationTimestamp": "garbage"},
        "status": {"succeeded": 1},
    }
    text, code = health_cronjob.format_cronjob_health(
        "homelab/configarr", _cronjob(), job, None, None, NOW
    )
    assert code == 1
    assert "failing closed" in text


FLUX_OWNER_LABEL = "kustomize.toolkit.fluxcd.io/name"
GATE = "longhorn-reconcile-deploy-gate-fda190fc"


def _flux_gate_job(name, created, app, kustomization, succeeded=1):
    labels = {"app": app}
    if kustomization is not None:
        labels[FLUX_OWNER_LABEL] = kustomization
    return {
        "metadata": {
            "name": name,
            "namespace": "longhorn-system",
            "creationTimestamp": created,
            "labels": labels,
        },
        "status": {"succeeded": succeeded, "failed": 0},
    }


def _reconcile_gate(created="2026-08-16T11:31:00Z", succeeded=1):
    return _flux_gate_job(
        GATE,
        created,
        "longhorn-reconcile",
        "longhorn-reconcile-verify",
        succeeded=succeeded,
    )


def test_latest_owned_job_ignores_another_cronjobs_flux_gate_job():
    """The decoy's CronJob name starts with this one's, so a prefix match would take it."""
    other = _flux_gate_job(
        "longhorn-reconcile-extra-deploy-gate-0badc0de",
        "2026-08-16T11:50:00Z",
        "longhorn-reconcile-extra",
        "longhorn-reconcile-extra-verify",
    )
    jobs = {"items": [_reconcile_gate(), other]}
    latest = health_cronjob.latest_owned_job(jobs, "longhorn-reconcile")
    assert latest is not None
    assert latest["metadata"]["name"] == GATE


def test_latest_owned_job_ignores_a_gate_named_job_no_verify_kustomization_applied():
    """The label check on its own: each decoy has the exact gate name and is newer than GATE."""
    unlabelled = _flux_gate_job(
        "longhorn-reconcile-deploy-gate-deadbeef",
        "2026-08-16T11:50:00Z",
        "longhorn-reconcile",
        None,
    )
    by_main = _flux_gate_job(
        "longhorn-reconcile-deploy-gate-0badc0de",
        "2026-08-16T11:55:00Z",
        "longhorn-reconcile",
        "longhorn-reconcile",
    )
    jobs = {"items": [_reconcile_gate(), unlabelled, by_main]}
    latest = health_cronjob.latest_owned_job(jobs, "longhorn-reconcile")
    assert latest is not None
    assert latest["metadata"]["name"] == GATE
