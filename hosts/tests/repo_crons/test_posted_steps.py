"""Examples of `posted_steps` that test_posted_steps_properties.py does not draw.

Run: uv run pytest hosts/tests/repo_crons/test_posted_steps.py
"""

import pytest
from test_ci_token_code_needs_approval import posted_steps

_READ = "${{ needs.producer.outputs.stepped }}"
_STEP = ("producer", "s")
_EVERY_OUTPUT = {_STEP, ("producer", "outputs.bare"), ("producer", "outputs.mixed")}


def _workflow(step: dict) -> dict:
    """A `token` job running `step` after a `producer` job with three kinds of output."""
    return {
        "jobs": {
            "producer": {
                "outputs": {
                    "stepped": "${{ steps.s.outputs.v }}",
                    "bare": "${{ inputs.x }}",
                    "mixed": "${{ steps.s.outputs.v || github.event.pull_request.body }}",
                },
                "steps": [{"id": "s"}],
            },
            "token": {
                "needs": ["producer"],
                "steps": [{"id": "own", "run": "true"}, step],
            },
        }
    }


@pytest.mark.parametrize(
    ("read", "posted"),
    [
        ("${{ toJSON(needs) }}", _EVERY_OUTPUT),
        ("${{ steps.own.outputs.v }}", {("token", "own")}),
        ("${{ needs.producer.outputs.mixed }}", {_STEP, ("producer", "outputs.mixed")}),
        ("${{ needs.producer.outputs.bare }}", {("producer", "outputs.bare")}),
        ("${{ needs.producer.result }} ${{ steps.own.outcome }}", set()),
    ],
    ids=["every-output", "same-job-step", "mixed-output", "no-step", "result-outcome"],
)
def test_a_token_step_posts_every_output_it_reads(
    read: str, posted: set[tuple[str, str]]
) -> None:
    step = {"env": {"GH_TOKEN": "${{ github.token }}", "X": read}}
    assert posted_steps(_workflow(step), "token") == posted


def test_a_script_action_posts_what_it_reads_and_a_condition_posts_nothing() -> None:
    """`actions/github-script` takes the token by default; an `if:` only selects the step."""
    script = {"uses": "actions/github-script@v8", "with": {"script": f"'{_READ}'"}}
    assert posted_steps(_workflow(script), "token") == {_STEP}
    condition = {"if": _READ, "env": {"GH_TOKEN": "${{ github.token }}"}}
    assert posted_steps(_workflow(condition), "token") == set()
