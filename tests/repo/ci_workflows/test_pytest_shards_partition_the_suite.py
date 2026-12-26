"""CI's pytest matrix must run every test file exactly once, in exactly one shard.

`scripts/dev/pytest_shard.py` decides which test modules each matrix leg runs. Two
failures here are silent from the passing side: a file assigned to no shard is never run, and
CI still reports a green leg for every shard; a file assigned to two shards costs time and hides nothing,
but says the split is not a partition and the first failure is a coin flip away.

The workflow half matters as much as the helper. The legs split by `pytest_shard.CI_LEGS`,
and the matrix a run with no plan starts must name every one of them. This guard pins that,
because a fallback list of five beside a split of six would drop a sixth of the suite with
no error to read anywhere.

Every assignment here packs the checkout's runner-seconds table, or counts every module alike
when it holds none (`scripts/lib/suite_tables.py`). This module does not check whether a file
is missing from it: the nightly sweep's `tables` job fills those gaps from CI's logs. Balance is reported by
`pytest_shard.py --check-durations`,
run as a step of CI's own `pytest` job. It measures each module while running it, so it sees a
heavy unweighted file in a quiet directory and a stale recorded number, which a static check
cannot. This module keeps the partition properties, which are about correctness rather than
balance.

Run: uv run pytest tests/repo/ci_workflows/test_pytest_shards_partition_the_suite.py
"""

import pytest
from dev import pytest_shard
from _helpers import REPO
from _workflow_rows import axis_values
from lib import yaml_fast
from lib.json_types import as_object

CI_WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"

KNOWN_TEST_FILES = frozenset(
    {
        "tests/repo/ci_workflows/test_pytest_shards_partition_the_suite.py",
        "tests/repo/ci_workflows/test_every_ci_job_is_gated.py",
        "scripts/validate/tests/renders/test_render_k8s.py",
        "scripts/dev/tests/fanout/test_held_branches.py",
        ".claude/hooks/tests/bash_guards/test_block_protected_bash.py",
    }
)


@pytest.mark.parametrize("shards", [1, 3, 4])
def test_the_shards_reassemble_into_the_whole_census(shards):
    """The same property read the other way round: through the entry point CI calls, and by
    union rather than by membership, so a bug in `shard_files`'s 1-based indexing shows up."""
    files = pytest_shard.census()
    union = []
    for shard in range(1, shards + 1):
        union += pytest_shard.shard_files(shard, shards, files=files)
    assert sorted(union) == files
    assert len(union) == len(set(union)), "a file was handed to more than one shard"


def test_the_census_finds_the_files_it_must_find():
    """Non-vacuity. An empty census makes every check above true and covers nothing."""
    census = set(pytest_shard.census())
    assert KNOWN_TEST_FILES <= census, (
        f"pytest_shard.census() no longer finds {sorted(KNOWN_TEST_FILES - census)}"
    )


def _pytest_job() -> dict:
    workflow: dict = as_object(yaml_fast.safe_load(CI_WORKFLOW.read_text()), "ci.yml")
    return workflow["jobs"]["pytest"]


def _plan_job() -> dict:
    workflow: dict = as_object(yaml_fast.safe_load(CI_WORKFLOW.read_text()), "ci.yml")
    return workflow["jobs"]["pytest_plan"]


def test_a_run_with_no_plan_starts_every_leg_the_split_fills():
    """`--shard` is 1-based and `shard_files` rejects anything outside 1..N. A fallback list
    shorter than `CI_LEGS` leaves the last legs' modules unrun on every push and dispatch."""
    shards = axis_values(_pytest_job()["strategy"]["matrix"]["shard"])
    assert shards == list(range(1, pytest_shard.CI_LEGS + 1)), (
        f"ci.yml's fallback shard list is {shards}"
    )


def test_the_workflow_measures_every_shard_and_checks_what_it_measured():
    """The measured coverage gate is a workflow step, so nothing in the suite makes it run.

    Three things have to hold together or the gate is green over nothing: the test step asks
    for every duration, it keeps the report, and a later step reads that same report. A step
    dropped or a path typed differently leaves `--check-durations` reading an absent file --
    which fails loudly -- or, worse, leaves the gate out of the job entirely with every leg
    still passing. It is a `run:` step rather than a pytest test because only the leg that ran
    a module has its measurement.
    """
    runs = [str(s.get("run", "")) for s in _pytest_job()["steps"]]
    suite = [r for r in runs if "-m pytest" in r]
    assert len(suite) == 1, "expected exactly one step to run the suite"
    assert "--durations=0" in suite[0], (
        "the gate sums per-file durations, which a truncated --durations=N cannot support"
    )
    log = "$RUNNER_TEMP/durations.log"
    assert log in suite[0], f"the test step must keep its report at {log}"
    gates = [r for r in runs if "--check-durations" in r]
    assert len(gates) == 1, "expected exactly one step to run the coverage gate"
    assert log in gates[0], (
        f"the gate must read the report the test step wrote at {log}"
    )


def test_every_leg_splits_by_the_count_the_plan_and_the_fallback_use():
    """A literal `--of 4` beside a six-leg matrix silently drops or double-runs part of the
    suite, and every leg still reports green. The legs and the plan take the default."""
    steps = _pytest_job()["steps"] + _plan_job()["steps"]
    runs = [
        str(s.get("run", "")) for s in steps if "pytest_shard.py" in str(s.get("run"))
    ]
    assert len(runs) == 4, runs
    assert not [r for r in runs if "--of" in r]
