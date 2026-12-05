"""The code a CI job runs with its write-scoped token is on the lander's approval list.

`TOKEN_JOBS` names the jobs. Each one's scripts are read from its steps and each script's
imports from a fresh interpreter, so a script or an import a job gains fails here until the
approval list names it.

A write-token job also posts what another job's step answered, and that code decides what the
token writes. `POSTED_STEPS` names those steps. Its scripts and imports are walked the same
way, and the link is asserted in both directions for `TOKEN_JOBS`: the token job must still read
each named step's output, and must read no output of a step the census does not name. Other
write-token jobs, such as promote.yml's `tag` and `settle`, read outputs of unlisted steps and
are not checked; whether to widen the census to them is the open question in
https://github.com/DanielH2018/server/issues/11461.

Run: uv run pytest hosts/tests/repo_crons/test_ci_token_code_needs_approval.py
"""

import copy
import functools
import os
import re
import sys

import pytest
from _helpers import REPO
from _setup_render import render_component_text
from deploy_tools.land_lib import policy
from lib import proc_testing, yaml_fast
from lib.json_types import as_object

# The jobs whose write-scoped token reaches a step that runs a script from the checkout.
TOKEN_JOBS = {"ci.yml": "prek", "promote.yml": "images"}
# The steps whose output a `TOKEN_JOBS` step posts, as (workflow, job, step id). Their job holds
# no write scope: the code is on the list for what the token writes, not for what it holds.
POSTED_STEPS = {("ci.yml", "pr_gates", "batch")}
_SCRIPT = re.compile(r"\bpython3? (scripts/[\w/]+\.py)")
_NEEDS_OUTPUT = re.compile(r"\bneeds\.([\w-]+)\.outputs\.([\w-]+)")
_STEP_OUTPUT = re.compile(r"\bsteps\.([\w-]+)\.outputs\.")
_LOADED = """
import runpy, sys
from pathlib import Path

root, script = Path.cwd().resolve(), Path(sys.argv[1]).resolve()
sys.path.insert(0, str(script.parent))
runpy.run_path(str(script), run_name="imported")
for module in list(sys.modules.values()):
    source = getattr(module, "__file__", None)
    if source and Path(source).resolve().is_relative_to(root):
        print(Path(source).resolve().relative_to(root).as_posix())
"""


def _workflow(name: str) -> dict:
    return as_object(
        yaml_fast.safe_load((REPO / ".github/workflows" / name).read_text()), name
    )


def _holds_a_token(env: dict) -> bool:
    return any("github.token" in str(value) for value in env.values())


def _executed_by(step: dict, env: dict) -> set[str]:
    """Each checkout file the step's scripts load, the scripts included."""
    ran: set[str] = set()
    for script in _SCRIPT.findall(step.get("run", "")):
        loaded = proc_testing.run(
            [sys.executable, "-c", _LOADED, script],
            cwd=REPO,
            env={**os.environ, "PYTHONPATH": env.get("PYTHONPATH", "")},
            check=True,
        )
        ran.update({script, *loaded.stdout.split()})
    return ran


def posted_steps(workflow: dict, job_name: str) -> set[tuple[str, str]]:
    """The (job, step id) pairs whose output a token-holding step of the job reads as data.

    A step's `if:` is not data: it decides whether the step posts, not what it posts. An output
    that no step of its job produces is named by its job output instead of a step id.
    """
    posted: set[tuple[str, str]] = set()
    for step in workflow["jobs"][job_name]["steps"]:
        env = {**workflow["jobs"][job_name].get("env", {}), **step.get("env", {})}
        if not _holds_a_token(env):
            continue
        data = [*env.values(), step.get("run", ""), *step.get("with", {}).values()]
        for needed, output in _NEEDS_OUTPUT.findall(" ".join(map(str, data))):
            produced = workflow["jobs"][needed].get("outputs", {}).get(output, "")
            ids = _STEP_OUTPUT.findall(str(produced)) or [f"outputs.{output}"]
            posted.update((needed, step_id) for step_id in ids)
    return posted


@functools.cache
def run_with_a_write_token() -> frozenset[str]:
    """Each checkout file a token job executes, or a step whose output a token job posts."""
    ran: set[str] = set()
    for name, job_name in TOKEN_JOBS.items():
        job = _workflow(name)["jobs"][job_name]
        assert "write" in job["permissions"].values(), f"{name}:{job_name}"
        for step in job["steps"]:
            env = {**job.get("env", {}), **step.get("env", {})}
            if _holds_a_token(env):
                ran |= _executed_by(step, env)
    for name, job_name, step_id in POSTED_STEPS:
        job = _workflow(name)["jobs"][job_name]
        step = next(s for s in job["steps"] if s.get("id") == step_id)
        ran |= _executed_by(step, {**job.get("env", {}), **step.get("env", {})})
    return frozenset(ran)


def approval_list(tmp_path) -> list[str]:
    listed = tmp_path / "approval-paths"
    listed.write_text(
        render_component_text("claude-code", "claude-land-approval-paths.j2")
    )
    return policy.read_approval_paths(str(listed))


def test_code_run_with_a_write_token_is_listed(tmp_path) -> None:
    ran = run_with_a_write_token()
    assert {
        "scripts/dev/tested_tree.py",
        "scripts/lib/tree_stack.py",
        "scripts/deploy_tools/ci_images.py",
        "hosts/lib/ci_verdict.py",
    } <= ran
    entries = approval_list(tmp_path)
    assert sorted(path for path in ran if not policy.listed(path, entries)) == []


def test_an_unlisted_import_of_a_token_step_is_flagged(tmp_path) -> None:
    entries = [p for p in approval_list(tmp_path) if p != "scripts/lib/tree_stack.py"]
    unlisted = [p for p in run_with_a_write_token() if not policy.listed(p, entries)]
    assert unlisted == ["scripts/lib/tree_stack.py"]


def assert_link(workflows: dict[str, dict]) -> None:
    """The token jobs of `workflows` post the output of exactly the `POSTED_STEPS`."""
    posted = {
        (name, *pair)
        for name, job_name in TOKEN_JOBS.items()
        for pair in posted_steps(workflows[name], job_name)
    }
    assert posted == POSTED_STEPS


def test_a_token_job_posts_the_output_of_exactly_the_named_steps() -> None:
    assert_link({name: _workflow(name) for name in TOKEN_JOBS})


def test_a_link_that_stops_or_widens_is_flagged() -> None:
    workflows = {name: _workflow(name) for name in TOKEN_JOBS}

    stopped = copy.deepcopy(workflows)
    for step in stopped["ci.yml"]["jobs"]["prek"]["steps"]:
        step.get("env", {}).pop("RECORDS", None)
    with pytest.raises(AssertionError):
        assert_link(stopped)

    widened = copy.deepcopy(workflows)
    ci = widened["ci.yml"]
    ci["jobs"]["pr_gates"]["outputs"]["extra"] = "${{ steps.other.outputs.value }}"
    post = next(s for s in ci["jobs"]["prek"]["steps"] if "RECORDS" in s.get("env", {}))
    post["env"]["EXTRA"] = "${{ needs.pr_gates.outputs.extra }}"
    with pytest.raises(AssertionError):
        assert_link(widened)


_TOKEN = "${{ github.token }}"
_READ = "${{ needs.producer.outputs.stepped }}"


@pytest.mark.parametrize(
    ("job_env", "step", "posted"),
    [
        ({}, {"env": {"GH_TOKEN": _TOKEN, "X": _READ}}, {("producer", "s")}),
        (
            {},
            {"env": {"GH_TOKEN": _TOKEN}, "run": f"echo {_READ}"},
            {("producer", "s")},
        ),
        ({}, {"env": {"GH_TOKEN": _TOKEN}, "with": {"x": _READ}}, {("producer", "s")}),
        ({"X": _READ}, {"env": {"GH_TOKEN": _TOKEN}}, {("producer", "s")}),
        ({"GH_TOKEN": _TOKEN}, {"env": {"X": _READ}}, {("producer", "s")}),
        (
            {},
            {"env": {"GH_TOKEN": _TOKEN, "X": "${{ needs.producer.outputs.bare }}"}},
            {("producer", "outputs.bare")},
        ),
        ({}, {"env": {"X": _READ}}, set()),
        ({}, {"if": _READ, "env": {"GH_TOKEN": _TOKEN}}, set()),
    ],
    ids=[
        "env",
        "run",
        "with",
        "job-env-read",
        "job-env-token",
        "no-step",
        "no-token",
        "if",
    ],
)
def test_a_token_step_posts_what_it_reads_from_env_run_or_with(job_env, step, posted):
    workflow = {
        "jobs": {
            "producer": {
                "outputs": {
                    "stepped": "${{ steps.s.outputs.v }}",
                    "bare": "${{ inputs.x }}",
                }
            },
            "token": {"env": job_env, "steps": [step]},
        }
    }
    assert posted_steps(workflow, "token") == posted
