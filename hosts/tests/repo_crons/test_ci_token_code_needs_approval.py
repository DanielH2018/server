"""The code a CI job runs with its write-scoped token is on the lander's approval list.

`TOKEN_JOBS` names the jobs. Each one's scripts are read from its steps and each script's
imports from a fresh interpreter, so a script or an import a job gains fails here until the
approval list names it. A step holds the token when any value it runs with names
`github.token` or `secrets.GITHUB_TOKEN`, or when it uses an action that takes the token by
default.

A write-token job also posts what another job's step answered, and that code decides what the
token writes. `POSTED_STEPS` names those steps. Its scripts and imports are walked the same
way, and the link is asserted in both directions for `TOKEN_JOBS`: the token job must still read
each named step's output, and must read no output of a step the census does not name. A read
counts in dotted or bracket form, wholesale as in `toJSON(needs)`, and from an earlier step of
the token job itself. A job output that mixes a step's answer with any other source is named
as itself, so the link fails until the census accounts for it. Each named step must run before
any other code of its job, and a job other than a token job must hold no write scope.

Other write-token jobs, such as promote.yml's `tag` and `settle`, read outputs of unlisted steps
and are not checked, and a token step's `if:` does not count as posting. The `DECIDED:` markers
at `TOKEN_JOBS` and `_data` record both rulings. A step that uses a local composite action runs
the scripts of the action's own steps, so those are walked too.

Run: uv run pytest hosts/tests/repo_crons/test_ci_token_code_needs_approval.py
"""

import copy
import functools
import json
import os
import re
import sys
from pathlib import Path

import pytest
from _helpers import REPO
from _setup_render import render_component_text
from deploy_tools.land_lib import policy
from lib import proc_testing, yaml_fast
from lib.json_types import as_object

# The jobs whose write-scoped token reaches a step that runs a script from the checkout.
# DECIDED: the census covers these jobs only, not every write-scoped job (operator, 2026-12-05).
# Widening it puts the promote pipeline and the renderer on the approval list: those paths took
# 217 of about 2,230 commits from 2026-11-05 to 2026-12-05, so about one PR in ten would wait
# for the operator. A wrong promote decision is caught after merge by the verify Jobs, the soak
# and the revert path.
TOKEN_JOBS = {"ci.yml": "prek", "promote.yml": "images"}
# The steps whose output a `TOKEN_JOBS` step posts, as (workflow, job, step id). Their job holds
# no write scope: the code is on the list for what the token writes, not for what it holds.
POSTED_STEPS = {("ci.yml", "pr_gates", "batch")}
_SCRIPT = re.compile(r"\bpython3? (scripts/[\w/]+\.py)")
_TOKEN = re.compile(r"\bgithub\.token\b|\bsecrets\.github_token\b", re.IGNORECASE)
# An action that takes the workflow's token when no input names one.
_TOKEN_BY_DEFAULT = ("actions/github-script@",)
_LOCAL_ACTION = ("./", "$/")
_EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
_BRACKET = re.compile(r"""\s*\[\s*['"]([\w-]+)['"]\s*\]""")
_REFERENCE = {
    context: re.compile(
        rf"(?<![\w.-]){context}\b((?:\s*\.\s*(?:[\w-]+|\*))*)", re.IGNORECASE
    )
    for context in ("needs", "steps")
}
# What an expression holds besides its references: operators, parentheses and space.
_GLUE = re.compile(r"[\s|&!()]")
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


def _action(root: Path, uses: str) -> dict:
    action = root / uses.split("/", 1)[1] / "action.yml"
    return as_object(yaml_fast.safe_load(action.read_text()), uses)


def _data(job: dict, step: dict) -> str:
    """Every value the step runs with, its job's `env` included.

    A step's `if:` decides whether it runs, not what it runs with, and its `name` and `id`
    only label it.
    """
    # DECIDED: a token step's `if:` reads, and the implicit `success()` an earlier step adds,
    # do not count as posting, though they decide a constant-payload post such as prek's
    # `ci/tested-tree` records (operator, 2026-12-05). Listing the files behind
    # `needs.pytest.outputs.scope` would cost about 50 approvals a month. Their failure is a
    # selection that runs no tests, which the nightly pytest-sweep.yml catches within a day.
    kept = [value for key, value in step.items() if key not in {"if", "name", "id"}]
    return "\n".join(_strings([job.get("env", {}), *kept]))


def _strings(value: object) -> list[str]:
    """Each scalar inside `value`, as written, so no repr escapes a quote inside it."""
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return [str(value)]


def _holds_a_token(job: dict, step: dict, root: Path = REPO) -> bool:
    """Whether the step, or a step of the local action it uses, runs with the token."""
    uses = str(step.get("uses", ""))
    expressions = " ".join(_expressions(_data(job, step)))
    if uses.startswith(_TOKEN_BY_DEFAULT) or _TOKEN.search(expressions):
        return True
    return uses.startswith(_LOCAL_ACTION) and any(
        _holds_a_token(job, inner, root)
        for inner in _action(root, uses)["runs"]["steps"]
    )


def _expressions(text: str) -> list[str]:
    """Each `${{ }}` expression in `text`, with `x['y']` rewritten as `x.y`."""
    return [_BRACKET.sub(r".\1", body) for body in _EXPRESSION.findall(text)]


def _paths(expression: str, context: str) -> list[list[str]]:
    """The names after each `context` reference in `expression`, `*` included.

    A bare `needs`, as in `toJSON(needs)`, reads as an empty list.
    """
    return [
        [name.strip() for name in path.split(".")[1:]]
        for path in _REFERENCE[context].findall(expression)
    ]


def _step_ids(job: dict, path: list[str]) -> set[str]:
    """The ids of the steps of `job` whose outputs a `steps` reference reads."""
    if path[1:] and path[1] != "outputs":
        return set()
    if path and path[0] != "*":
        return {path[0]}
    return {step["id"] for step in job["steps"] if "id" in step}


def _outputs_read(workflow: dict, job: dict, path: list[str]) -> set[tuple[str, str]]:
    """The (job, output) pairs a `needs` reference of `job` reads."""
    if path[1:] and path[1] != "outputs":
        return set()
    if path and path[0] != "*":
        needed = [path[0]]
    else:
        needs = job.get("needs", [])
        needed = [needs] if isinstance(needs, str) else needs
    if path[2:] and path[2] != "*":
        return {(name, path[2]) for name in needed}
    return {
        (name, output)
        for name in needed
        for output in workflow["jobs"][name].get("outputs", {})
    }


def _producers(workflow: dict, job_name: str, output: str) -> set[tuple[str, str]]:
    """The (job, step id) pairs a job output carries, and `outputs.<name>` for any other source.

    A literal, another context or a function in the output's value counts as another source,
    so an output that mixes a step's answer with anything else is also named as itself.
    """
    job = workflow["jobs"][job_name]
    produced = str(job.get("outputs", {}).get(output, ""))
    ids: set[str] = set()
    other = bool(_EXPRESSION.sub("", produced).strip())
    for expression in _expressions(produced):
        for path in _paths(expression, "steps"):
            ids |= _step_ids(job, path)
        other |= bool(_GLUE.sub("", _REFERENCE["steps"].sub("", expression)))
    posted = {(job_name, step_id) for step_id in ids}
    if other or not ids:
        posted.add((job_name, f"outputs.{output}"))
    return posted


def _executed_by(step: dict, env: dict, root: Path = REPO) -> set[str]:
    """Each checkout file the step's scripts load, the scripts included.

    A step that uses a local action, `./` or `$/`, runs the scripts of each of its steps.
    `root` is the checkout the action is read from.
    """
    ran: set[str] = set()
    uses = str(step.get("uses", ""))
    if uses.startswith(_LOCAL_ACTION):
        for inner in _action(root, uses)["runs"]["steps"]:
            ran |= _executed_by(inner, {**env, **inner.get("env", {})}, root)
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

    A read of another job's output names the steps that output carries, and a read of a step
    of the same job names that step. An output that no step alone produces is named by its
    job output instead of a step id.
    """
    job = workflow["jobs"][job_name]
    posted: set[tuple[str, str]] = set()
    for step in job["steps"]:
        if not _holds_a_token(job, step):
            continue
        for expression in _expressions(_data(job, step)):
            for path in _paths(expression, "needs"):
                for needed, output in _outputs_read(workflow, job, path):
                    posted |= _producers(workflow, needed, output)
            for path in _paths(expression, "steps"):
                posted |= {(job_name, step_id) for step_id in _step_ids(job, path)}
    return posted


@functools.cache
def run_with_a_write_token() -> frozenset[str]:
    """Each checkout file a token job executes, or a step whose output a token job posts."""
    ran: set[str] = set()
    for name, job_name in TOKEN_JOBS.items():
        job = _workflow(name)["jobs"][job_name]
        assert "write" in job["permissions"].values(), f"{name}:{job_name}"
        for step in job["steps"]:
            if _holds_a_token(job, step):
                ran |= _executed_by(step, {**job.get("env", {}), **step.get("env", {})})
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


# One file per walk: `tree_stack.py` only a posted step loads, `ci_images.py` only a token job.
@pytest.mark.parametrize(
    "dropped", ["scripts/lib/tree_stack.py", "scripts/deploy_tools/ci_images.py"]
)
def test_an_unlisted_file_on_either_walk_is_flagged(tmp_path, dropped) -> None:
    entries = [p for p in approval_list(tmp_path) if p != dropped]
    unlisted = [p for p in run_with_a_write_token() if not policy.listed(p, entries)]
    assert unlisted == [dropped]


def assert_link(workflows: dict[str, dict]) -> None:
    """The token jobs of `workflows` post the output of exactly the `POSTED_STEPS`."""
    posted = {
        (name, *pair)
        for name, job_name in TOKEN_JOBS.items()
        for pair in posted_steps(workflows[name], job_name)
    }
    assert posted == POSTED_STEPS


def assert_posted_steps_are_sealed(workflows: dict[str, dict]) -> None:
    """Each posted step runs before any other code of its job, in a job that writes nothing.

    Only `actions/checkout` may run before it: an earlier step could change `GITHUB_ENV`,
    `GITHUB_PATH` or the checkout under it. A posted step of a token job holds that job's
    scope anyway, so the scope is asserted only for the other jobs.
    """
    for name, job_name, step_id in POSTED_STEPS:
        workflow = workflows[name]
        job = workflow["jobs"][job_name]
        ids = [s.get("id") for s in job["steps"]]
        before = job["steps"][: ids.index(step_id)]
        assert all(
            "run" not in s and str(s.get("uses", "")).startswith("actions/checkout@")
            for s in before
        ), f"{name}:{job_name}: code runs before step {step_id}"
        if TOKEN_JOBS.get(name) == job_name:
            continue
        scope = job.get("permissions", workflow.get("permissions"))
        assert scope == "read-all" or (
            isinstance(scope, dict) and "write" not in scope.values()
        ), f"{name}:{job_name} holds {scope!r}"


def test_a_token_job_posts_the_output_of_exactly_the_named_steps() -> None:
    workflows = {name: _workflow(name) for name in TOKEN_JOBS}
    assert_link(workflows)
    assert_posted_steps_are_sealed(workflows)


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

    mixed = copy.deepcopy(workflows)
    outputs = mixed["ci.yml"]["jobs"]["pr_gates"]["outputs"]
    outputs["batch-records"] = (
        "${{ steps.batch.outputs.records || github.event.pull_request.body }}"
    )
    with pytest.raises(AssertionError):
        assert_link(mixed)


@pytest.mark.parametrize(
    "earlier",
    [
        {"run": "python3 scripts/dev/anything.py"},
        {"uses": "./.github/actions/setup"},
    ],
    ids=["run", "local-action"],
)
def test_code_before_a_posted_step_is_flagged(earlier) -> None:
    workflows = {name: _workflow(name) for name in TOKEN_JOBS}
    steps = workflows["ci.yml"]["jobs"]["pr_gates"]["steps"]
    steps.insert(
        next(i for i, s in enumerate(steps) if s.get("id") == "batch"), earlier
    )
    with pytest.raises(AssertionError, match="code runs before"):
        assert_posted_steps_are_sealed(workflows)


@pytest.mark.parametrize(
    ("job_scope", "workflow_scope"),
    [
        ({"contents": "read", "statuses": "write"}, {"contents": "read"}),
        (None, None),
        (None, "write-all"),
    ],
    ids=["job-write", "default-scope", "workflow-write-all"],
)
def test_a_posted_step_in_a_job_that_writes_is_flagged(
    job_scope, workflow_scope
) -> None:
    workflows = {name: _workflow(name) for name in TOKEN_JOBS}
    ci = workflows["ci.yml"]
    for owner, scope in ((ci["jobs"]["pr_gates"], job_scope), (ci, workflow_scope)):
        owner.pop("permissions", None)
        if scope is not None:
            owner["permissions"] = scope
    with pytest.raises(AssertionError, match="holds"):
        assert_posted_steps_are_sealed(workflows)


def _write_action(root, name: str, steps: list[dict]) -> None:
    action = root / ".github/actions" / name / "action.yml"
    action.parent.mkdir(parents=True)
    action.write_text(json.dumps({"runs": {"using": "composite", "steps": steps}}))


@pytest.mark.parametrize(
    ("uses", "nested", "token_inside"),
    [
        ("./.github/actions/x", False, False),
        ("$/.github/actions/x", False, False),
        ("$/.github/actions/x", True, False),
        ("$/.github/actions/x", True, True),
    ],
    ids=["dot", "dollar", "nested", "token-inside-the-action"],
)
def test_a_local_action_a_token_step_uses_is_walked(
    tmp_path, uses, nested, token_inside
) -> None:
    unlisted = "scripts/dev/pytest_shard.py"
    run: dict = {"shell": "bash", "run": f"python3 {unlisted}"}
    if token_inside:
        run["env"] = {"GH_TOKEN": "${{ github.token }}"}
    runs = [run]
    if nested:
        _write_action(tmp_path, "inner", runs)
        runs = [{"uses": "$/.github/actions/inner"}]
    _write_action(tmp_path, "x", runs)
    step = {"uses": uses}
    if not token_inside:
        step["with"] = {"token": "${{ github.token }}"}
    assert _holds_a_token({}, step, tmp_path)
    ran = _executed_by(step, {}, tmp_path)
    entries = approval_list(tmp_path)
    assert unlisted in {path for path in ran if not policy.listed(path, entries)}
