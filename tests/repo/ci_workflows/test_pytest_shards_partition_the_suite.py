"""CI's pytest matrix must run every test file exactly once, in exactly one shard.

`scripts/dev/pytest_shard.py` decides which test modules each matrix leg runs. A file assigned
to no shard is never run, and CI still reports a green leg for every shard.

The legs split by `pytest_shard.CI_LEGS`, and the matrix a run with no plan starts must name
every one of them: a fallback list of five beside a split of six drops a sixth of the suite
with no error to read anywhere. Balance is `pytest_shard.py --check-durations`'s, which measures
each module while CI runs it.

Run: uv run pytest tests/repo/ci_workflows/test_pytest_shards_partition_the_suite.py
"""

import pytest
from dev import pytest_shard
from _ci_conditions import ci_jobs
from _workflow_rows import axis_values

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


def test_a_run_with_no_plan_starts_every_leg_the_split_fills():
    """`--shard` is 1-based and `shard_files` rejects anything outside 1..N. A fallback list
    shorter than `CI_LEGS` leaves the last legs' modules unrun on every push and dispatch."""
    shards = axis_values(ci_jobs()["pytest"]["strategy"]["matrix"]["shard"])
    assert shards == list(range(1, pytest_shard.CI_LEGS + 1)), (
        f"ci.yml's fallback shard list is {shards}"
    )


def test_every_leg_splits_by_the_count_the_plan_and_the_fallback_use():
    """A literal `--of 4` beside a six-leg matrix silently drops or double-runs part of the
    suite, and every leg still reports green. The legs and the plan take the default."""
    jobs = ci_jobs()
    steps = jobs["pytest"]["steps"] + jobs["pytest_plan"]["steps"]
    runs = [
        str(s.get("run", "")) for s in steps if "pytest_shard.py" in str(s.get("run"))
    ]
    assert len(runs) == 4, runs
    assert not [r for r in runs if "--of" in r]
