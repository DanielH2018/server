"""Properties of `posted_steps`: every way a token step can hold a token and read an output.

Run: uv run pytest hosts/tests/repo_crons/test_posted_steps_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st
from test_ci_token_code_needs_approval import posted_steps

# Each token form, as where it goes (`step` for a key of the step itself) and what it adds.
_TOKENS: dict[str, tuple[str, dict[str, str]]] = {
    "github-token": ("env", {"GH_TOKEN": "${{ github.token }}"}),
    "secrets-token": ("env", {"GH_TOKEN": "${{ secrets.GITHUB_TOKEN }}"}),
    "secrets-bracket-token": ("env", {"GH_TOKEN": "${{ secrets['GITHUB_TOKEN'] }}"}),
    "github-bracket-token": ("env", {"GH_TOKEN": '${{ github["token"] }}'}),
    "job-env-token": ("job", {"GH_TOKEN": "${{ github.token }}"}),
    "with-token": ("with", {"github-token": "${{ github.token }}"}),
    "github-script": ("step", {"uses": "actions/github-script@v8"}),
}
_READS = [
    "needs.producer.outputs.stepped",
    "needs['producer'].outputs['stepped']",
    'needs["producer"]["outputs"]["stepped"]',
    "needs . producer . outputs . stepped",
    "needs.*.outputs.stepped",
    "toJSON(needs.producer.outputs)",
    "toJSON(needs.producer)",
    "toJSON(needs)",
]
_PLACES = ["env", "job", "with", "run", "working-directory"]
# Text beside each expression, as a script holds it; a quote of either kind must not hide one.
_BESIDE = ["", 'echo "x" ', "echo 'x' ", """echo "it's" """]


def _workflow(token: str | None, read: str, place: str, beside: str) -> dict:
    job_env: dict = {}
    step: dict = {"uses": "o/a@v1"}
    expression = f"{beside}${{{{ {read} }}}}"
    if place == "env":
        step["env"] = {"X": expression}
    elif place == "job":
        job_env["X"] = expression
    elif place == "with":
        step["with"] = {"x": expression}
    else:
        step[place] = expression
    if token is not None:
        where, value = _TOKENS[token]
        if where != "step":
            value = {key: f"{beside}{text}" for key, text in value.items()}
        if where == "job":
            job_env.update(value)
        elif where == "step":
            step.update(value)
        else:
            step[where] = {**step.get(where, {}), **value}
    return {
        "jobs": {
            "producer": {
                "outputs": {"stepped": "${{ steps.s.outputs.v }}"},
                "steps": [{"id": "s"}],
            },
            "token": {"needs": "producer", "env": job_env, "steps": [step]},
        }
    }


@given(
    st.sampled_from(sorted(_TOKENS)),
    st.sampled_from(_READS),
    st.sampled_from(_PLACES),
    st.sampled_from(_BESIDE),
)
def test_a_token_step_reports_the_step_behind_every_read(token, read, place, beside):
    workflow = _workflow(token, read, place, beside)
    assert posted_steps(workflow, "token") == {("producer", "s")}


@given(st.sampled_from(_READS), st.sampled_from(_PLACES), st.sampled_from(_BESIDE))
def test_a_step_without_a_token_reports_nothing(read, place, beside):
    assert posted_steps(_workflow(None, read, place, beside), "token") == set()
