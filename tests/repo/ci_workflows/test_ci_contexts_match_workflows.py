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

import pytest
from lib import yaml_fast
from lib.json_types import as_object
from _helpers import REPO
from lib.estate import shared_vars


from deploy_tools import await_ci


def _workflow_job_names(workflow: str | None = None) -> set[str]:
    """The check-run name of every job in `workflow`: its `name:`, or its id when it has none.

    `workflow` is a workflow file's text, ci.yml's by default. Read from the parsed workflow,
    so a step's `name:` can never enter the set however the file is indented (#3663).
    """
    if workflow is None:
        workflow = (REPO / ".github" / "workflows" / "ci.yml").read_text()
    parsed: dict = as_object(yaml_fast.safe_load(workflow), "workflow")
    jobs = parsed["jobs"]
    return {str(job.get("name", job_id)) for job_id, job in jobs.items()}


def _contexts_in(variables: dict, key: str) -> set[str]:
    """`key`'s list in the parsed variables, asserting it is a literal list."""
    contexts = variables.get(key)
    assert isinstance(contexts, list), f"{key} is not a literal list"
    return {str(c) for c in contexts}


def _gate_contexts() -> set[str]:
    """The gate every deploy path grades by, read from the YAML rather than from the rendered
    settings file, which is root-owned and only exists on daniel-box. It is
    `ci_required_contexts` in estate/vars.yml since H7.2e."""
    return _contexts_in(shared_vars(), "ci_required_contexts")


def test_await_ci_requires_exactly_what_the_gate_requires():
    assert await_ci.required_contexts() == _gate_contexts()


def test_the_gate_context_parse_actually_finds_names():
    """A regex that matched nothing would make the equality test compare two empty sets --
    and an empty required set is the disarmed gate await_ci refuses to report against."""
    assert _gate_contexts()


def test_every_required_context_names_a_real_job():
    missing = await_ci.required_contexts() - _workflow_job_names()
    assert not missing, f"required contexts naming no ci.yml job: {sorted(missing)}"


def test_the_workflow_parse_actually_finds_jobs():
    """A regex that matched nothing would make the coverage test vacuously true."""
    assert _workflow_job_names(), "parsed no job names out of ci.yml"


def test_a_steps_name_never_enters_the_job_names():
    workflow = (
        "jobs:\n"
        "  lint:\n"
        "    name: ruff\n"
        "    steps:\n"
        "      - name: Run ruff\n"
        "        run: ruff check\n"
        "  pytest:\n"
        "    steps:\n"
        "    - name: Run pytest\n"
        "      run: pytest\n"
    )
    assert _workflow_job_names(workflow) == {"ruff", "pytest"}


def test_a_reference_in_place_of_the_list_is_flagged(tmp_path):
    """The reject half: a Jinja reference where the list belongs is no literal list."""
    path = tmp_path / "all.yml"
    path.write_text('ci_required_contexts: "{{ other_contexts }}"\n')
    with pytest.raises(AssertionError, match="not a literal list"):
        _contexts_in(
            as_object(yaml_fast.safe_load(path.read_text()), "all.yml"),
            "ci_required_contexts",
        )
