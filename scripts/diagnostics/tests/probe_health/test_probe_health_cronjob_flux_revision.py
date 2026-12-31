"""`probe.py health` judges a Flux-owned CronJob role against the revision Flux applies.

A Flux-owned role has no release record, so its CronJob gate has no `applied_at`. The gate
Job whose pod template's `homelab/role-digest8` equals Kustomization `<tag>`'s
`homelab/content-digest[:8]` is the run of the revision Flux applies; any other Job is not.

Run: uv run pytest scripts/diagnostics/tests/probe_health/test_probe_health_cronjob_flux_revision.py
"""

import pytest

from _probe_health_fixtures import NOW, current_checkout, fake_kubectl, pods

from diagnostics.probe_lib import health, health_cronjob
from diagnostics.probe_lib.health_kubectl import (
    k8s_cronjob_args,
    k8s_job_pods_args,
    k8s_jobs_args,
)
from lib.exit_codes import PROBE_ROLLING
from lib.tag_kinds import VERIFY

CONTENT = "2ca4de5ca3037532ff2e1c787780516d6c6d5a4d0e8a4953d677c9ad1c171a2f"
CURRENT = CONTENT[:8]
EARLIER = "7fabd86c"
NS = "longhorn-system"
CONTENT_DIGEST = "homelab/content-digest"
ROLE_DIGEST8 = "homelab/role-digest8"
# The read `homelab-readonly` makes of Kustomization `longhorn-reconcile`.
KUSTOMIZATION_ARGS = (
    "-n",
    "flux-system",
    "get",
    "kustomizations.kustomize.toolkit.fluxcd.io",
    "longhorn-reconcile",
    "-o",
    "json",
)


def _gate(cronjob, digest8, created, name_digest, succeeded=1, applier=VERIFY.suffix):
    """A gate Job as `<cronjob>-verify` applies it: ownerless, Flux-labelled, digest-stamped."""
    return {
        "metadata": {
            "name": f"{cronjob}-deploy-gate-{name_digest}",
            "namespace": NS,
            "creationTimestamp": created,
            "labels": {"kustomize.toolkit.fluxcd.io/name": f"{cronjob}{applier}"},
        },
        "spec": {"template": {"metadata": {"annotations": {ROLE_DIGEST8: digest8}}}},
        "status": {"succeeded": succeeded, "failed": 0},
    }


def _firing(cronjob, name, created):
    return {
        "metadata": {
            "name": name,
            "namespace": NS,
            "creationTimestamp": created,
            "ownerReferences": [
                {"kind": "CronJob", "name": cronjob, "controller": True}
            ],
        },
        "status": {"succeeded": 1, "failed": 0},
    }


_KUSTOMIZATION = {"metadata": {"annotations": {CONTENT_DIGEST: CONTENT}}}


def _tools(jobs, kustomization, restarts=0):
    """A kubectl serving the hourly CronJob, `jobs` and each one's pod."""
    cronjob = {
        "metadata": {"name": "longhorn-reconcile", "namespace": NS},
        "spec": {"schedule": "17 * * * *"},
    }
    served = {
        tuple(k8s_cronjob_args("longhorn-reconcile", NS)): cronjob,
        tuple(k8s_jobs_args(NS)): {"items": jobs},
        KUSTOMIZATION_ARGS: kustomization,
    }
    for job in jobs:
        served[tuple(k8s_job_pods_args(job["metadata"]["name"], NS))] = pods(
            ("longhorn-reconcile", restarts, None)
        )
    return fake_kubectl(lambda args: served.get(tuple(args)))


def _verdict(jobs, kustomization=_KUSTOMIZATION, restarts=0):
    """`format_role_cronjob_health` over what `_fetch_cronjob` reads for a Flux-owned role."""
    fetched = health._fetch_cronjob(
        "longhorn-reconcile",
        "longhorn-reconcile",
        NS,
        _tools(jobs, kustomization, restarts),
    )
    checked = [(NS, "longhorn-reconcile", *fetched)]
    return health.format_role_cronjob_health("longhorn-reconcile", checked, NOW)


def test_flux_revision_ignores_another_cronjobs_gate_with_the_same_digest():
    """A role's CronJobs share the role digest, so the digest alone names no CronJob."""
    jobs = {"items": [_gate("other", CURRENT, "2026-08-16T11:31:00Z", "bbbbbbbb")]}
    revision = health_cronjob.flux_revision(_KUSTOMIZATION, jobs, "longhorn-reconcile")
    assert revision == health_cronjob.FluxRevision(CURRENT, None)


def test_health_fails_when_the_newest_gate_job_predates_the_applied_revision():
    """The gate and a later firing both ran an earlier revision."""
    jobs = [
        _gate("longhorn-reconcile", EARLIER, "2026-08-16T08:00:00Z", "aaaaaaaa"),
        _firing(
            "longhorn-reconcile", "longhorn-reconcile-29123457", "2026-08-16T11:17:00Z"
        ),
    ]
    text, code = _verdict(jobs)
    assert code == 1, text
    assert (
        f"no gate Job carries the revision Flux applies (homelab/role-digest8 {CURRENT})"
        in text
    )


def test_health_passes_on_the_gate_job_of_the_applied_revision():
    jobs = [
        _firing(
            "longhorn-reconcile", "longhorn-reconcile-29123457", "2026-08-16T11:17:00Z"
        ),
        _gate("longhorn-reconcile", CURRENT, "2026-08-16T11:31:00Z", "bbbbbbbb"),
    ]
    text, code = _verdict(jobs)
    assert code == 0, text
    assert (
        "longhorn-reconcile-deploy-gate-bbbbbbbb succeeded since the last deploy"
        in text
    )


def test_health_passes_on_a_firing_after_the_applied_revisions_gate():
    jobs = [
        _gate("longhorn-reconcile", CURRENT, "2026-08-16T11:00:00Z", "bbbbbbbb"),
        _firing(
            "longhorn-reconcile", "longhorn-reconcile-29123457", "2026-08-16T11:17:00Z"
        ),
    ]
    text, code = _verdict(jobs)
    assert code == 0, text
    assert "longhorn-reconcile-29123457 succeeded since the last deploy" in text


def test_health_fails_the_applied_revisions_gate_when_it_failed():
    jobs = [
        _gate(
            "longhorn-reconcile",
            CURRENT,
            "2026-08-16T11:31:00Z",
            "bbbbbbbb",
            succeeded=0,
        )
    ]
    jobs[0]["status"]["failed"] = 1
    text, code = _verdict(jobs)
    assert code == 1, text
    assert "longhorn-reconcile-deploy-gate-bbbbbbbb FAILED" in text


def test_health_fails_a_gate_that_has_not_finished():
    created = "2026-08-16T11:59:00Z"
    gate = _gate("longhorn-reconcile", CURRENT, created, "bbbbbbbb", succeeded=0)
    text, code = _verdict([gate])
    assert code == 1
    assert "has not finished" in text


def test_health_reads_a_scheduled_run_after_the_gate_as_still_rolling():
    running = _firing(
        "longhorn-reconcile", "longhorn-reconcile-29123457", "2026-08-16T11:59:00Z"
    )
    running["status"] = {"active": 1}
    gate = _gate("longhorn-reconcile", CURRENT, "2026-08-16T11:31:00Z", "bbbbbbbb")
    text, code = _verdict([gate, running])
    assert code == PROBE_ROLLING, text


def test_health_fails_a_gate_whose_pod_restarted():
    created = "2026-08-16T11:31:00Z"
    gate = _gate("longhorn-reconcile", CURRENT, created, "bbbbbbbb")
    text, code = _verdict([gate], restarts=1)
    assert code == 1
    assert "restarted" in text


@pytest.mark.parametrize(
    "decoy",
    [
        _firing("longhorn-seed", "longhorn-seed-29123457", "2026-08-16T11:50:00Z"),
        _gate("longhorn-reconcile-extra", CURRENT, "2026-08-16T11:50:00Z", "0badc0de"),
        _gate(
            "longhorn-reconcile",
            CURRENT,
            "2026-08-16T11:50:00Z",
            "deadbeef",
            applier="",
        ),
        {
            "metadata": {
                "name": "longhorn-reconcile-deploy-gate-deadbeef",
                "creationTimestamp": "2026-08-16T11:50:00Z",
            }
        },
    ],
    ids=[
        "another-cronjobs-firing",
        "a-gate-of-a-cronjob-whose-name-starts-with-this-one",
        "a-gate-name-applied-by-the-main-kustomization",
        "a-gate-name-flux-did-not-apply",
    ],
)
def test_latest_owned_job_ignores_a_newer_job_that_is_not_this_cronjobs(decoy):
    gate = _gate("longhorn-reconcile", CURRENT, "2026-08-16T11:31:00Z", "bbbbbbbb")
    jobs = {"items": [gate, decoy]}
    assert health_cronjob.latest_owned_job(jobs, "longhorn-reconcile") is gate


def test_health_fails_closed_when_the_kustomization_is_missing():
    jobs = [_gate("longhorn-reconcile", CURRENT, "2026-08-16T11:31:00Z", "bbbbbbbb")]
    text, code = _verdict(jobs, None)
    assert code == 1, text
    assert "carries no homelab/content-digest annotation" in text


def test_run_health_reads_the_revision_for_a_flux_owned_cronjob_role(capsys):
    jobs = [_gate("longhorn-reconcile", EARLIER, "2026-08-16T08:00:00Z", "aaaaaaaa")]
    code = health.run_health(
        "longhorn-reconcile",
        served="prod",
        tools=_tools(jobs, _KUSTOMIZATION),
        stale_reason=current_checkout,
    )
    assert code == 1
    assert "no gate Job carries the revision Flux applies" in capsys.readouterr().out


def test_the_kustomization_is_read_by_role_and_not_by_cronjob_name():
    asked = [
        "failed-pod-reaper" if arg == "longhorn-reconcile" else arg
        for arg in KUSTOMIZATION_ARGS
    ]
    tools = fake_kubectl(lambda args: _KUSTOMIZATION if args == asked else None)
    *_, revision = health._fetch_cronjob(
        "failed-pod-reaper", "failed-pod-reaper-addons", "kube-system", tools
    )
    assert revision == health_cronjob.FluxRevision(CURRENT, None)
