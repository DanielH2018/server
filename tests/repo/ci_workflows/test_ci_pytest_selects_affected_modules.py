"""CI's pytest legs run a pull request's selection, and every other event's whole census.

`scripts/dev/pytest_shard.py --changed-since` picks the modules and
`scripts/dev/tests/ci/test_pytest_shard_selection.py` covers it. This module holds the workflow
to the things the script cannot see: which events hand it a base, that the plan diffs against
the base its legs do on every event, that each leg hands the plan back, and that the tests run
on every leg whose list is not empty.

Run: uv run pytest tests/repo/ci_workflows/test_ci_pytest_selects_affected_modules.py
"""

import pytest
from _ci_conditions import ci_jobs, evaluate
from _workflow_rows import CI, load, triggers
from lib.proc_testing import fake_bin, run

SELECT = "Select this shard's test files"


def _run_step(tmp_path, step: dict, tool: str, event: str, passed: dict) -> str:
    """What `step` hands `tool` on `event`, with `tool` replaced by an echo.

    The step's own `env:` names each variable, so a variable the workflow stops passing is
    unset here too.
    """
    stubs = fake_bin(tmp_path / "bin", **{tool: 'echo "$@"\n'})
    done = run(
        ["bash", "-c", step["run"]],
        cwd=tmp_path,
        stub_bin=stubs,
        env={
            "PATH": "/usr/bin:/bin",
            "GITHUB_EVENT_NAME": event,
            "RUNNER_TEMP": str(tmp_path),
            **{name: passed[value] for name, value in step["env"].items()},
        },
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def _arguments(
    tmp_path, event: str, green_base: str = "", planned: str = "", tables: str = ""
) -> str:
    """What the select step hands `uv` on `event`."""
    step = next(s for s in ci_jobs()["pytest"]["steps"] if s.get("name") == SELECT)
    passed = {
        "${{ matrix.shard }}": "2",
        "${{ needs.prove.outputs.base }}": green_base,
        "${{ needs.pytest_plan.outputs.legs }}": planned,
        "${{ needs.pytest_plan.outputs.tables }}": tables,
    }
    return _run_step(tmp_path, step, "uv", event, passed)


def _since(arguments: str) -> str | None:
    """The base `arguments` pass as `--changed-since`, or None when they pass none."""
    words = arguments.split()
    return (
        words[words.index("--changed-since") + 1]
        if "--changed-since" in words
        else None
    )


def _plans(event: str, green_base: str) -> bool:
    """Whether the plan step's `if:` runs it on `event` with `green_base`."""
    condition = _plan_step()["if"].replace("needs.prove.outputs.base", repr(green_base))
    return evaluate(condition, event)


def _plan_step() -> dict:
    return next(s for s in ci_jobs()["pytest_plan"]["steps"] if s.get("id") == "plan")


@pytest.mark.parametrize(
    ("event", "green_base", "base"),
    [
        ("pull_request", "", "HEAD^1"),
        ("push", "f" * 40, "f" * 40),
        ("push", "", None),
        ("workflow_dispatch", "", None),
    ],
    ids=["pull-request", "push", "push-with-no-green-ancestor", "dispatch"],
)
def test_a_leg_diffs_against_the_base_its_event_names(
    tmp_path, event, green_base, base
):
    arguments = _arguments(tmp_path, event, green_base)

    assert "pytest_shard.py --shard 2" in arguments
    assert _since(arguments) == base


@pytest.mark.parametrize(
    ("output", "value"), [("planned", "[1,2]"), ("tables", "d" * 64)]
)
def test_a_leg_hands_the_split_what_the_plan_published(tmp_path, output, value):
    words = _arguments(tmp_path, "pull_request", **{output: value}).split()

    assert words[words.index(f"--{output}") + 1] == value
    assert f"--{output}" not in _arguments(tmp_path, "pull_request")


@pytest.mark.parametrize("green_base", ["", "f" * 40], ids=["no-base", "a-base"])
@pytest.mark.parametrize("event", sorted(triggers(load(CI))))
def test_the_plan_diffs_against_the_base_its_legs_select_against(
    tmp_path, event, green_base
):
    """A plan from another base than its legs' starts too few legs, or legs over the census."""
    legs_since = _since(_arguments(tmp_path, event, green_base))
    plan_since = None
    if _plans(event, green_base):
        passed = {"scripts": "scripts", "${{ needs.prove.outputs.base }}": green_base}
        arguments = _run_step(tmp_path, _plan_step(), "python3", event, passed)
        assert arguments.split()[:2] == ["scripts/dev/pytest_shard.py", "--plan"]
        plan_since = _since(arguments)

    assert plan_since == legs_since


def test_the_tests_run_on_every_leg_with_a_file():
    [suite] = [
        s for s in ci_jobs()["pytest"]["steps"] if "-m pytest" in str(s.get("run"))
    ]

    assert suite["if"] == "steps.select.outputs.count != '0'"
