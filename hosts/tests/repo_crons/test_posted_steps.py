"""Examples of `posted_steps`: which outputs a token step reads, and which reads do not count.

Run: uv run pytest hosts/tests/repo_crons/test_posted_steps.py
"""

import pytest
from test_ci_token_code_needs_approval import posted_steps

_TOKEN_EXPR = "${{ github.token }}"
_READ = "${{ needs.producer.outputs.stepped }}"
_EVERY_OUTPUT = {
    ("producer", "s"),
    ("producer", "outputs.bare"),
    ("producer", "outputs.mixed"),
}


@pytest.mark.parametrize(
    ("job_env", "step", "posted"),
    [
        ({}, {"env": {"GH_TOKEN": _TOKEN_EXPR, "X": _READ}}, {("producer", "s")}),
        (
            {},
            {"env": {"GH_TOKEN": _TOKEN_EXPR}, "run": f"echo {_READ}"},
            {("producer", "s")},
        ),
        (
            {},
            {"env": {"GH_TOKEN": _TOKEN_EXPR}, "with": {"x": _READ}},
            {("producer", "s")},
        ),
        ({"X": _READ}, {"env": {"GH_TOKEN": _TOKEN_EXPR}}, {("producer", "s")}),
        ({"GH_TOKEN": _TOKEN_EXPR}, {"env": {"X": _READ}}, {("producer", "s")}),
        (
            {},
            {"env": {"GH_TOKEN": "${{ secrets.GITHUB_TOKEN }}", "X": _READ}},
            {("producer", "s")},
        ),
        (
            {},
            {"uses": "o/a@v1", "with": {"github-token": _TOKEN_EXPR, "x": _READ}},
            {("producer", "s")},
        ),
        (
            {},
            {"uses": "actions/github-script@v8", "with": {"script": f"'{_READ}'"}},
            {("producer", "s")},
        ),
        (
            {},
            {
                "env": {
                    "GH_TOKEN": _TOKEN_EXPR,
                    "X": "${{ needs['producer'].outputs['stepped'] }}",
                }
            },
            {("producer", "s")},
        ),
        (
            {},
            {
                "env": {
                    "GH_TOKEN": _TOKEN_EXPR,
                    "X": "${{ toJSON(needs.producer.outputs) }}",
                }
            },
            _EVERY_OUTPUT,
        ),
        (
            {},
            {"env": {"GH_TOKEN": _TOKEN_EXPR, "X": "${{ toJSON(needs) }}"}},
            _EVERY_OUTPUT,
        ),
        (
            {},
            {"env": {"GH_TOKEN": _TOKEN_EXPR}, "working-directory": _READ},
            {("producer", "s")},
        ),
        (
            {},
            {
                "env": {"GH_TOKEN": _TOKEN_EXPR},
                "run": "echo ${{ steps.own.outputs.v }}",
            },
            {("token", "own")},
        ),
        (
            {},
            {
                "env": {
                    "GH_TOKEN": _TOKEN_EXPR,
                    "X": "${{ needs.producer.outputs.mixed }}",
                }
            },
            {("producer", "s"), ("producer", "outputs.mixed")},
        ),
        (
            {},
            {
                "env": {
                    "GH_TOKEN": _TOKEN_EXPR,
                    "X": "${{ needs.producer.outputs.bare }}",
                }
            },
            {("producer", "outputs.bare")},
        ),
        (
            {},
            {
                "env": {
                    "GH_TOKEN": _TOKEN_EXPR,
                    "X": "${{ needs.producer.result }} ${{ steps.own.outcome }}",
                }
            },
            set(),
        ),
        ({}, {"env": {"X": _READ}}, set()),
        ({}, {"if": _READ, "env": {"GH_TOKEN": _TOKEN_EXPR}}, set()),
    ],
    ids=[
        "env",
        "run",
        "with",
        "job-env-read",
        "job-env-token",
        "secrets-token",
        "with-token",
        "github-script-default-token",
        "bracket",
        "to-json-outputs",
        "to-json-needs",
        "working-directory",
        "same-job-step",
        "mixed-output",
        "no-step",
        "result-and-outcome",
        "no-token",
        "if",
    ],
)
def test_a_token_step_posts_every_output_it_reads(job_env, step, posted):
    workflow = {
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
                "env": job_env,
                "steps": [{"id": "own", "run": "true"}, step],
            },
        }
    }
    assert posted_steps(workflow, "token") == posted
