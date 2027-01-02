"""Every required CI context names a real job of ci.yml.

A name that no longer matches a `name:` in .github/workflows/ci.yml silently drops a required
check. `ci_verdict` holds the verdict at `pending` for a required name with no runs, so a stale
name does not fail open -- it hangs every wait for master CI.

Run: uv run pytest tests/repo/ci_workflows/test_ci_contexts_match_workflows.py
"""

from _ci_conditions import ci_jobs
from deploy_tools import await_ci


def test_every_required_context_names_a_real_job():
    # A job's check-run is its `name:`, or its id when it has none.
    names = {str(job.get("name", job_id)) for job_id, job in ci_jobs().items()}
    missing = await_ci.required_contexts() - names
    assert not missing, f"required contexts naming no ci.yml job: {sorted(missing)}"
