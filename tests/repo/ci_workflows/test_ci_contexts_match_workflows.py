"""await_ci's required CI contexts must match the shared gate, and both must name real jobs.

Two drifts, each an outage of its own shape:

A name that no longer matches a `name:` in .github/workflows/ci.yml silently drops a required
check. `ci_verdict` holds the verdict at `pending` for a required name with no runs, so a stale
name does not fail open -- it hangs the wait forever.

A set that differs from `ci_required_contexts` breaks the "agree by construction" claim
await_ci rests on. A name await_ci requires and the gate does not parks a landing that
checkout-sync's gate would have passed; the reverse lets a session deploy past a gate
checkout-sync would have held. So the two sets must be EQUAL, not merely overlapping.

Run: uv run pytest tests/repo/ci_workflows/test_ci_contexts_match_workflows.py
"""

from _ci_conditions import ci_jobs
from deploy_tools import await_ci
from lib.estate import shared_vars


def _gate_contexts() -> set[str]:
    """`ci_required_contexts` in estate/vars.yml, the gate every deploy path grades by.

    The rendered settings file is root-owned and only exists on daniel-box.
    """
    contexts = shared_vars()["ci_required_contexts"]
    assert isinstance(contexts, list), "ci_required_contexts is not a literal list"
    return {str(c) for c in contexts}


def test_await_ci_requires_exactly_what_the_gate_requires():
    assert await_ci.required_contexts() == _gate_contexts()


def test_every_required_context_names_a_real_job():
    # A job's check-run is its `name:`, or its id when it has none.
    names = {str(job.get("name", job_id)) for job_id, job in ci_jobs().items()}
    missing = await_ci.required_contexts() - names
    assert not missing, f"required contexts naming no ci.yml job: {sorted(missing)}"
