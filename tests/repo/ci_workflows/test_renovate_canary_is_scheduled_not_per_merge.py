"""The unpinned Renovate config canary runs on a schedule, and the PR-side job still exists.

The push-to-master run of `renovate config validator` is a daily workflow: per-merge buys
nothing over daily, and the unpinned fetch fails for minutes after each of Renovate's ~8 daily
npm publishes. Two things must both stay true, and each is easy to lose alone:

- ci.yml's job must NOT run on push (or the flake is back), yet MUST still run on a PR, because
  `renovate config validator` is a required merge context. A job that skipped on PRs too would
  leave every PR waiting on a context that never reports.
- Something else must carry the canary. Dropping the push trigger without the scheduled
  workflow would leave a config Renovate stops accepting undetected until renovate.json is next
  touched.

Run: uv run pytest tests/repo/ci_workflows/test_renovate_canary_is_scheduled_not_per_merge.py
"""

from _workflow_rows import CI, jobs, load, runs, steps, triggers

CANARY = ".github/workflows/renovate-config-canary.yml"
SCRIPT = "scripts/validate/renovate_config.sh"


def test_the_pr_job_skips_push_but_not_pull_request():
    condition = str(jobs(load(CI))["renovate-config"].get("if", ""))
    assert "push" in condition, (
        "renovate-config runs on push again; the publish-window flake is back"
    )
    # The quoted event name, so the draft arm's `github.event.pull_request.draft` passes.
    assert "'pull_request'" not in condition, (
        "renovate-config must still run on a PR: it is a required merge context"
    )


def test_the_canary_is_scheduled_and_dispatchable():
    on = triggers(load(CANARY))
    assert on["schedule"], "the canary has no schedule"
    assert "workflow_dispatch" in on, (
        "the canary cannot be run by hand after a config edit"
    )
    assert "push" not in on and "pull_request" not in on


def test_the_pr_job_and_the_canary_run_the_validator():
    for workflow, job in ((CI, "renovate-config"), (CANARY, "validate")):
        scripts = [runs(step) for step in steps(jobs(load(workflow))[job])]
        assert any(SCRIPT in script for script in scripts), f"{workflow}: {job}"
