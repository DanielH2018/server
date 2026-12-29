#!/usr/bin/env python3
"""Executing tests for checks 9 and 10 — the filesystem trim's evidence plane.

Check 9 reads what the job SAID; check 10 reads whether it ran at all. Both live in
`longhorn_cron_evidence_logic.py`.

The trim is Longhorn's `trim` RecurringJob, so its fixtures are a CronJob, Jobs and a pod log.
The pod-log lines are copied from a live run of longhorn-manager v1.13.0 and matched as written:
a reword upstream fails these rather than silently blinding the check.

Run: uv run pytest scripts/lib/tests/longhorn/test_longhorn_backup_health_cron_evidence.py
"""

from lib.longhorn_lib import longhorn_cron_evidence_logic as logic

_NOW = 1_700_000_000.0


def _ts(epoch: float) -> str:
    import datetime as _dt

    return _dt.datetime.fromtimestamp(epoch, tz=_dt.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _cronjob(schedule="10 6 * * *", last_s=_NOW - 3600, suspend=False):
    status = {"lastScheduleTime": _ts(last_s)} if last_s is not None else {}
    return {
        "metadata": {"name": "trim", "creationTimestamp": _ts(_NOW - 30 * 86400)},
        "spec": {"schedule": schedule, "suspend": suspend},
        "status": status,
    }


def _job(name, created_s, failed=False, label="trim"):
    condition = {"type": "Failed" if failed else "Complete", "status": "True"}
    return {
        "metadata": {
            "name": name,
            "creationTimestamp": _ts(created_s),
            "labels": {"recurring-job.longhorn.io": label},
        },
        "status": {"conditions": [condition]},
    }


_JOBS = [_job("trim-29893330", _NOW - 3600)]
# A healthy run's first line names a failure Longhorn retries past; it is not a trim failure.
_POD_CLEAN = (
    '[pod/trim-29893330-f2mm2/trim] time="2026-11-02T06:10:00Z" level=warning '
    'msg="Failed to create Longhorn manager API client, retrying" func=recurringjob.newAPIClient\n'
    '[pod/trim-29893330-f2mm2/trim] time="2026-11-02T06:10:06Z" level=info '
    'msg="Finished recurring filesystem trim" job=trim\n'
)
# One volume's failure as longhorn-manager v1.13.0 writes it: the volume job's error, which
# carries `volumeName=`, then `startJob`'s warning, which carries `volume=`.
_POD_FAILED = _POD_CLEAN + (
    '[pod/trim-29893330-f2mm2/trim] time="2026-11-02T06:11:00Z" level=error '
    'msg="Failed to run volume job" error="failed to complete filesystem-trim for '
    'pvc-0123: timeout" job=trim task=filesystem-trim volumeName=pvc-0123\n'
    '[pod/trim-29893330-f2mm2/trim] time="2026-11-02T06:11:00Z" level=warning '
    'msg="Failed to run recurring job for volume" error="failed to complete '
    'filesystem-trim for pvc-0123: timeout" job=trim volume=pvc-0123\n'
)


def test_trim_evidence_is_clean_on_a_clean_run():
    assert logic.check_trim(_cronjob(), _JOBS, _POD_CLEAN, _NOW) == []


def test_trim_evidence_names_the_volume_from_each_failure_shape():
    """Each of Longhorn's failure lines names its volume a different way; each one counts once."""
    prefix = '[pod/trim-29893330-f2mm2/trim] time="2026-11-02T06:12:00Z" level=error '
    log = _POD_FAILED + (
        prefix
        + 'msg="Failed to initialize job for volume pvc-0456" error="not found" job=trim\n'
        + prefix
        + 'msg="Failed to run volume job" error="timeout" job=trim volumeName=pvc-0789\n'
    )
    problems = logic.check_trim(_cronjob(), _JOBS, log, _NOW)
    assert len(problems) == 1
    assert problems[0][1].endswith(
        "failed on 3 volume(s) on its last run — freed blocks are "
        "still being backed up: pvc-0123, pvc-0456, pvc-0789"
    )


def test_trim_evidence_reads_only_the_newest_jobs_pod():
    """A failed Job's pod can outlive it beside a newer clean run, and is not today's verdict."""
    old = _POD_FAILED.replace("trim-29893330-f2mm2", "trim-29891890-aaaaa")
    jobs = _JOBS + [_job("trim-29891890", _NOW - 86400 - 3600)]
    assert logic.check_trim(_cronjob(), jobs, _POD_CLEAN + old, _NOW) == []


def test_trim_evidence_is_flagged_on_a_failed_job():
    jobs = [_job("trim-29893330", _NOW - 3600, failed=True)]
    problems = logic.check_trim(_cronjob(), jobs, "", _NOW)
    assert [msg for _, msg in problems] == [
        "the trim Job trim-29893330 failed — see its pod log in longhorn-system"
    ]


def test_trim_is_flagged_when_its_cronjob_is_gone():
    """The RecurringJob deleted, or Longhorn not reconciling it: no trim is scheduled."""
    problems = logic.check_trim(None, _JOBS, _POD_CLEAN, _NOW)
    assert problems == [
        (
            4,
            "the trim RecurringJob has no CronJob, so Longhorn schedules no filesystem trim",
        )
    ]


def test_trim_liveness_is_flagged_past_one_period_of_the_schedule():
    problems = logic.check_trim(_cronjob(last_s=_NOW - 27 * 3600), _JOBS, "", _NOW)
    assert [msg for _, msg in problems] == [
        "the trim CronJob (10 6 * * *) last started a Job 27h ago — it has stopped running"
    ]


def test_trim_liveness_reads_the_period_from_the_schedule():
    """A weekly schedule allows a week of silence, read from the CronJob, not a baked key."""
    assert (
        logic.check_trim(
            _cronjob("10 6 * * 1", last_s=_NOW - 6 * 86400), _JOBS, "", _NOW
        )
        == []
    )


def test_trim_liveness_is_flagged_on_a_schedule_it_cannot_judge():
    problems = logic.check_trim(_cronjob("*/5 6 * * *"), _JOBS, "", _NOW)
    assert len(problems) == 1 and "cannot be judged" in problems[0][1]


def test_trim_liveness_is_flagged_on_a_suspended_cronjob():
    problems = logic.check_trim(_cronjob(suspend=True), _JOBS, "", _NOW)
    assert [msg for _, msg in problems] == [
        "the trim CronJob is suspended, so no filesystem trim runs"
    ]


def test_trim_evidence_skips_the_arms_whose_read_failed():
    """The caller reports the failed Job or pod-log read itself; one fault is one problem."""
    assert logic.check_trim(_cronjob(), None, _POD_FAILED, _NOW) == []
    assert logic.check_trim(_cronjob(), _JOBS, None, _NOW) == []
