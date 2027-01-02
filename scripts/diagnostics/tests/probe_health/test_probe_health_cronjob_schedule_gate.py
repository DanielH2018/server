"""`probe.py health` gates a Flux CronJob that no gate Job runs on its schedule instead.

The restore drill ships no `<cronjob>-deploy-gate-<hash>` Job, because a copy of it runs a real
restore. Its CronJob carries `homelab/gate: schedule`, and the gate judges it against the time
Flux first applied the revision: with no Job it passes for one schedule period and fails after,
and with a scheduled firing it reads that firing the way a gate Job is read.

Run: uv run pytest scripts/diagnostics/tests/probe_health/test_probe_health_cronjob_schedule_gate.py
"""

from datetime import datetime, timedelta, timezone

from _probe_health_fixtures import QUIET, current_checkout, fake_kubectl
from diagnostics.probe_lib import health
from diagnostics.probe_lib.health_cronjob import (
    FluxRevision,
    flux_revision,
    format_schedule_gated,
    revision_applied_at,
)

NOW = datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc)
NAME = "homelab/longhorn-restore-drill"
REVISION = "prod@sha256:94ea22bc"
CRONJOB = {
    "metadata": {"name": "longhorn-restore-drill"},
    "spec": {"schedule": "10 2,4 * * *", "suspend": False},
}


def _iso(when):
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _kustomization(applied):
    """Kustomization `longhorn-restore-drill` as kustomize-controller reports it live."""
    return {
        "metadata": {"annotations": {"homelab/content-digest": "52909571cef5"}},
        "status": {
            "lastAppliedRevision": REVISION,
            "history": [
                {"firstReconciled": _iso(applied), "metadata": {"revision": REVISION}},
                {
                    "firstReconciled": _iso(applied - timedelta(days=1)),
                    "metadata": {"revision": "prod@sha256:8f2f1584"},
                },
            ],
        },
    }


def _firing(created, succeeded=1):
    return {
        "metadata": {
            "name": "longhorn-restore-drill-29881690",
            "creationTimestamp": _iso(created),
            "ownerReferences": [
                {
                    "kind": "CronJob",
                    "name": "longhorn-restore-drill",
                    "controller": True,
                }
            ],
        },
        "status": {"succeeded": succeeded, "failed": 1 - succeeded},
    }


def _gate(latest_job, applied, cronjob=CRONJOB):
    checked = [
        (
            "homelab",
            "longhorn-restore-drill",
            cronjob,
            latest_job,
            None,
            FluxRevision("52909571", None, _iso(applied)),
        )
    ]
    return health.format_role_cronjob_health(
        "longhorn-restore-drill", checked, NOW, frozenset(), frozenset({NAME})
    )


def test_no_job_inside_one_schedule_period_of_the_apply_passes():
    text, code = _gate(None, NOW - timedelta(hours=23))
    assert code == 0, text
    assert "first scheduled run is still due" in text


def test_no_job_past_one_schedule_period_of_the_apply_fails():
    text, code = _gate(None, NOW - timedelta(hours=25))
    assert code == 1, text
    assert "its first scheduled run never came" in text


def test_a_scheduled_firing_with_no_gate_job_passes_under_the_marker():
    """The state measured live on 2026-10-25: the 04:10 firing, no gate Job."""
    text, code = _gate(_firing(NOW - timedelta(hours=8)), NOW - timedelta(hours=1))
    assert code == 0, text
    assert "within its '10 2,4 * * *' schedule" in text


def test_a_failed_firing_under_the_marker_fails():
    text, code = _gate(_firing(NOW - timedelta(hours=1), succeeded=0), NOW)
    assert code == 1, text
    assert "FAILED" in text


def test_a_last_success_older_than_two_schedule_periods_fails():
    text, code = _gate(_firing(NOW - timedelta(days=3)), NOW - timedelta(hours=3))
    assert code == 1
    assert "overdue" in text


def test_a_schedule_the_gate_cannot_size_fails_closed():
    cronjob = {**CRONJOB, "spec": {"schedule": "*/15 * * * *"}}
    firing = _firing(NOW - timedelta(hours=8))
    text, code = _gate(firing, NOW - timedelta(hours=3), cronjob)
    assert code == 1
    assert "failing closed" in text


def test_an_unreadable_apply_time_fails_closed():
    firing = _firing(NOW - timedelta(hours=8))
    for applied_at in (None, "not a time"):
        revision = FluxRevision("52909571", None, applied_at)
        text, code = format_schedule_gated(NAME, CRONJOB, firing, None, revision, NOW)
        assert code == 1, text
        assert "failing closed" in text


def test_the_apply_time_is_the_live_revisions_history_entry():
    applied = NOW - timedelta(hours=3)
    kustomization = _kustomization(applied)
    assert revision_applied_at(kustomization) == _iso(applied)
    assert flux_revision(kustomization, {"items": []}, "longhorn-restore-drill") == (
        FluxRevision("52909571", None, _iso(applied))
    )
    kustomization["status"]["lastAppliedRevision"] = "prod@sha256:unseen"
    assert revision_applied_at(kustomization) is None
    assert revision_applied_at(None) is None


def test_run_health_routes_the_drill_through_the_schedule_gate(capsys):
    """The marker reaches the gate from the real render: the failure is the schedule gate's own.

    Without the routing the same cluster reads "no Job found".
    """
    kustomization = _kustomization(NOW)
    del kustomization["status"]["history"]
    code = health.run_health(
        "longhorn-restore-drill",
        served="prod",
        tools=fake_kubectl(
            lambda args: {
                "cronjob": CRONJOB,
                "jobs": {"items": []},
                "kustomizations.kustomize.toolkit.fluxcd.io": kustomization,
            }.get(args[3])
        ),
        prom=QUIET,
        stale_reason=current_checkout,
    )
    out = capsys.readouterr().out
    assert code == 1, out
    assert "records no apply time" in out
