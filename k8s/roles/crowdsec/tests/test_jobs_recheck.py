"""`run_job` runs a failed job once more, and only the second run is the verdict.

Run: uv run pytest k8s/roles/crowdsec/tests/test_jobs_recheck.py
"""

import subprocess

import crowdsec_jobs as cj

JOB = next(job for job in cj.JOBS if job.tag == "crowdsec-appsec-verify")


def _run(*codes: int):
    """Runs JOB with a child that exits with each of `codes` in turn."""
    left = list(codes)
    exported, slept = [], []
    rc = cj.run_job(
        JOB,
        runner=lambda argv, **kw: subprocess.CompletedProcess(argv, left.pop(0), "x\n"),
        out=lambda line: None,
        export=lambda tag, ok, now: exported.append(ok),
        sleep=slept.append,
    )
    assert left == []
    return rc, exported, slept


def test_one_failed_run_exports_no_failure():
    assert _run(1, 0) == (0, [True], [cj.RECHECK_S])


def test_a_second_failed_run_is_the_verdict():
    assert _run(1, 1) == (1, [False], [cj.RECHECK_S])


def test_a_clean_run_is_not_repeated():
    assert _run(0) == (0, [True], [])
