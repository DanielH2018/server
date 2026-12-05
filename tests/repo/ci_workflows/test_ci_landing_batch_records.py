"""A landing batch's run records the tree it tested on each member's head.

`pr_gates` stacks the members beside the tests and hands the gate one record per member; the
gate posts them once every job has passed. Each step's `run:` is executed with its tools
stubbed, so what it hands on is checked, not read.

Run: uv run pytest tests/repo/ci_workflows/test_ci_landing_batch_records.py
"""

import subprocess

import pytest
from _ci_conditions import ci_jobs, evaluate
from dev import tested_tree
from lib.json_types import JsonValue
from lib.proc_testing import fake_bin, path_with

STACK_STEP = "Stack the batch's members"
POST_STEP = "Record the tested tree on each batch member's head"


def _step(job: str, name: str) -> dict:
    return next(s for s in ci_jobs()[job]["steps"] if s.get("name") == name)


@pytest.mark.parametrize(
    ("event", "facts", "stacks"),
    [
        ("pull_request", {"queue": True}, True),
        ("pull_request", {}, False),
        # A fork's run must not stack a head with the run's token in reach.
        ("pull_request", {"queue": True, "same_repo": False}, False),
        ("push", {"queue": True}, False),
    ],
    ids=["batch", "ordinary", "fork", "push"],
)
def test_only_a_batch_run_of_this_repository_stacks_its_members(event, facts, stacks):
    assert evaluate(_step("pr_gates", STACK_STEP)["if"], event, **facts) is stacks


@pytest.mark.parametrize(
    ("event", "facts", "records"),
    [
        ("pull_request", {"queue": True}, True),
        ("pull_request", {}, False),
        # A fork's run has a read-only token, and its code must not hold a writing one.
        ("pull_request", {"queue": True, "same_repo": False}, False),
        ("pull_request", {"queue": True, "prove": "success", "proven": "true"}, False),
        ("push", {"queue": True}, False),
        ("pull_request", {"queue": True, "scope": "selected"}, True),
        # No leg reached its select step, so nothing says what the run tested.
        ("pull_request", {"queue": True, "scope": ""}, False),
    ],
    ids=["batch", "ordinary", "fork", "proven", "push", "selected", "no-scope"],
)
def test_only_a_batch_run_of_this_repository_records_its_members(event, facts, records):
    assert evaluate(_step("prek", POST_STEP)["if"], event, **facts) is records


@pytest.mark.parametrize(
    ("job", "name"), [("pr_gates", STACK_STEP), ("prek", POST_STEP)]
)
def test_a_batch_step_cannot_turn_its_job_red_or_outlast_it(job, name):
    """A batch whose trees are not recorded lands one at a time; it must not go red."""
    step = _step(job, name)
    assert step["continue-on-error"] is True
    assert step["timeout-minutes"] < ci_jobs()[job]["timeout-minutes"]


def test_a_hung_batch_ends_inside_the_stacking_step_with_the_scripts_message():
    """The budget bounds every API read, the fetch and the stacking at once.

    The step's limit also covers the interpreter's start and the two `git rev-parse`s.
    """
    step_s = _step("pr_gates", STACK_STEP)["timeout-minutes"] * 60
    assert tested_tree.STACK_BUDGET_S + 15 <= step_s


def test_the_stacking_step_gets_the_runs_base_and_tree_and_the_body_as_data(tmp_path):
    jobs = ci_jobs()
    stack = _step("pr_gates", STACK_STEP)
    # A merge needs each head's merge base, and no credential stays in the checkout.
    checkout = next(s for s in jobs["pr_gates"]["steps"] if "uses" in s)
    assert checkout["with"]["fetch-depth"] == 0
    assert checkout["with"]["persist-credentials"] is False
    # The body is free text: it reaches the script in the environment, never in the script.
    assert stack["env"][tested_tree.BODY_ENV] == "${{ github.event.pull_request.body }}"
    assert "github.event" not in stack["run"]
    outputs = jobs["pr_gates"]["outputs"]
    assert outputs["batch-records"] == f"${{{{ steps.{stack['id']}.outputs.records }}}}"
    seen = tmp_path / "argv"
    stubs = fake_bin(
        tmp_path / "bin",
        git='#!/usr/bin/env bash\necho "git:$2"\n',
        python3=f"#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > {seen}\n",
    )
    # The step's own variables and the two the runner sets: the script runs under `set -u`.
    env = {name: f"${name}" for name in stack["env"]} | {
        "PATH": path_with(stubs),
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_SHA": "merge",
    }
    subprocess.run(["bash", "-c", stack["run"]], env=env, timeout=30, check=True)
    assert seen.read_text().split() == [
        *["scripts/dev/tested_tree.py", "stack-batch", "--repo", "o/r"],
        *["--base", "git:merge^1", "--tested-tree", "git:merge^{tree}"],
    ]


def _post(tmp_path, records: str) -> list[dict[str, str]]:
    """Run the gate's batch step on `records` with `gh` stubbed; each status it posted."""
    post = _step("prek", POST_STEP)
    assert post["env"]["RECORDS"] == "${{ needs.pr_gates.outputs.batch-records }}"
    assert "${{" not in post["run"]
    # The readers accept a record only when it points at this run, as the PR's own does.
    own = _step("prek", "Record the tested tree on the PR head")
    assert post["env"]["RUN_URL"] == own["env"]["RUN_URL"]
    calls = tmp_path / "calls"
    calls.mkdir(parents=True)
    stubs = fake_bin(
        tmp_path / "bin",
        gh=f"#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > {calls}/$$\n",
    )
    env = {
        "PATH": path_with(stubs),
        "GITHUB_REPOSITORY": "o/r",
        "RECORDS": records,
        "RUN_URL": "https://github.com/o/r/actions/runs/7",
    }
    subprocess.run(["bash", "-c", post["run"]], env=env, timeout=30)
    posted = []
    for call in calls.iterdir():
        _api, path, *args = call.read_text().splitlines()
        fields = [args[i + 1] for i, arg in enumerate(args) if arg == "-f"]
        posted.append({"path": path} | dict(f.split("=", 1) for f in fields))
    return sorted(posted, key=lambda status: status["path"])


def test_the_gate_posts_each_record_as_a_status_the_reader_accepts(tmp_path):
    heads, trees = ("1" * 40, "2" * 40), ("3" * 40, "4" * 40)
    records = f"7:{heads[0]}:{trees[0]} 8:{heads[1]}:{trees[1]}"
    posted = _post(tmp_path, records)
    assert [s.pop("path") for s in posted] == [f"repos/o/r/statuses/{h}" for h in heads]
    assert [s["description"] for s in posted] == list(trees)
    for status, head in zip(posted, heads, strict=True):
        written: JsonValue = {**status, "creator": {"login": tested_tree.CREATOR}}
        proven, why = tested_tree.head_is_proven(_serving([written]), "o/r", head)
        assert proven, why


def _serving(statuses: JsonValue) -> tested_tree.Get:
    """A `get` that answers every path with `statuses`."""
    return lambda _path: statuses


def test_the_gate_posts_nothing_when_a_record_is_malformed(tmp_path):
    good = f"7:{'1' * 40}:{'3' * 40}"
    assert _post(tmp_path / "malformed", f"{good} 8:main:{'4' * 40}") == []
    assert _post(tmp_path / "empty", "") == []
