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

Both workflows run one script, so the retry cannot drift between them.

Run: uv run pytest tests/repo/ci_workflows/test_renovate_canary_is_scheduled_not_per_merge.py
"""

from pathlib import Path

from _helpers import REPO
from lib import yaml_fast
from lib.json_types import as_object

CI = REPO / ".github" / "workflows" / "ci.yml"
CANARY = REPO / ".github" / "workflows" / "renovate-config-canary.yml"
SCRIPT = "scripts/validate/renovate_config.sh"


def _job(workflow: Path, job_id: str) -> dict:
    doc: dict = as_object(yaml_fast.safe_load(workflow.read_text()), workflow.name)
    jobs = doc["jobs"]
    assert job_id in jobs, f"{workflow.name} no longer declares job {job_id!r}"
    return jobs[job_id]


def _run_lines(job: dict) -> list[str]:
    return [step["run"] for step in job["steps"] if "run" in step]


def test_the_pr_job_skips_push_but_not_pull_request():
    job = _job(CI, "renovate-config")
    condition = str(job.get("if", ""))
    assert "push" in condition, (
        "renovate-config runs on push again; the publish-window flake is back"
    )
    # The quoted event name, so the draft arm's `github.event.pull_request.draft` passes.
    assert "'pull_request'" not in condition, (
        "renovate-config must still run on a PR: it is a required merge context"
    )


def test_the_canary_is_scheduled_and_dispatchable():
    workflow: dict = as_object(yaml_fast.safe_load(CANARY.read_text()), CANARY.name)
    triggers = workflow[True]  # PyYAML parses the `on:` key as True
    assert "schedule" in triggers and triggers["schedule"], "the canary has no schedule"
    assert "workflow_dispatch" in triggers, (
        "the canary cannot be run by hand after a config edit"
    )
    assert "push" not in triggers and "pull_request" not in triggers


def test_both_workflows_run_the_one_retrying_script():
    assert (REPO / SCRIPT).exists()
    for workflow, job_id in ((CI, "renovate-config"), (CANARY, "validate")):
        runs = _run_lines(_job(workflow, job_id))
        assert any(SCRIPT in line for line in runs), (
            f"{workflow.name} does not run {SCRIPT}"
        )
        assert not any("npx" in line for line in runs), (
            f"{workflow.name} still fetches Renovate through npx, outside the retry"
        )


def test_the_canary_runs_one_at_a_time_in_its_own_group():
    """A `workflow_dispatch` near 09:00 UTC can overlap the scheduled run.

    The group must be keyed on the workflow alone. The file exists to keep the canary out of
    ci.yml's head-SHA group, so a key carrying `github.ref` or `github.sha` would undo that.
    """
    workflow = as_object(yaml_fast.safe_load(CANARY.read_text()), CANARY.name)
    concurrency = workflow.get("concurrency")
    assert isinstance(concurrency, dict), "the canary has no concurrency group"
    group = str(concurrency.get("group", ""))
    assert "github.workflow" in group, (
        f"canary concurrency group {group!r} is not the workflow"
    )
    assert "github.ref" not in group and "github.sha" not in group, (
        f"canary concurrency group {group!r} is keyed on a commit; it must never share ci.yml's"
    )
    assert concurrency.get("cancel-in-progress") is True, (
        "a superseded canary run is not a commit's verdict; cancel it rather than queue it"
    )
