"""`lib/suite_tables.py`: which stored tables a checkout takes, and what a failed fetch leaves.

`gh` is a stand-in, so nothing here makes a network call.

Run: uv run pytest scripts/lib/tests/utils/test_suite_tables.py
"""

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from lib import suite_tables

NOW = datetime(2026, 10, 10, 12, 0, tzinfo=UTC)
HERE = 7


def _artifact(run_id, hour, *, branch="master", head_repo=HERE, expired=False) -> dict:
    return {
        "expired": expired,
        "created_at": f"2026-10-10T{hour:02d}:00:00Z",
        "workflow_run": {
            "id": run_id,
            "head_branch": branch,
            "repository_id": HERE,
            "head_repository_id": head_repo,
        },
    }


def _listing(*artifacts):
    return lambda *args, **kwargs: {"artifacts": list(artifacts)}


def _download(**files: str):
    def run(*args, **kwargs):
        scratch = Path(args[args.index("--dir") + 1])
        for name, body in files.items():
            (scratch / f"{name}.json").write_text(body)

    return run


def test_newest_takes_only_an_unexpired_master_run_of_this_repository():
    read = _listing(
        _artifact(1, 8),
        _artifact(2, 9),
        _artifact(3, 10, head_repo=99),  # a fork whose branch is also `master`
        _artifact(4, 11, branch="claude/trial"),
        _artifact(5, 11, expired=True),
    )

    stored = suite_tables.newest(read=read)

    assert stored is not None and stored.run_id == 2


def test_a_fetch_puts_both_tables_in_the_checkout(tmp_path):
    line = suite_tables.fetch(
        tmp_path,
        read=_listing(_artifact(2, 9)),
        run=_download(affected_tests="a", pytest_shard_runner_weights="w"),
        now=lambda: NOW,
    )

    assert line == "suite tables: fetched from run 2, stored 3h ago"
    assert suite_tables.affected_path(tmp_path).read_text() == "a"
    assert suite_tables.weights_path(tmp_path).read_text() == "w"


def _raises(exc):
    def run(*args, **kwargs):
        raise exc

    return run


@pytest.mark.parametrize(
    ("read", "run"),
    [
        pytest.param(_listing(), _download(), id="none-stored"),
        pytest.param(
            _raises(subprocess.CalledProcessError(1, "gh", stderr="HTTP 403\nmore\n")),
            _download(),
            id="listing-refused",
        ),
        pytest.param(
            _listing(_artifact(2, 9)),
            _raises(subprocess.TimeoutExpired("gh", 60)),
            id="download-timed-out",
        ),
        pytest.param(
            _listing(_artifact(2, 9)),
            _download(pytest_shard_runner_weights="w"),
            id="stored-without-the-affected-table",
        ),
        pytest.param(lambda *a, **k: {"message": "Not Found"}, _download(), id="shape"),
    ],
)
def test_a_fetch_that_gets_no_tables_says_so_in_one_line(tmp_path, read, run):
    line = suite_tables.fetch(tmp_path, read=read, run=run)

    assert line.startswith("suite tables: ") and "\n" not in line
    assert suite_tables.digest(tmp_path) == ""


def test_the_digest_moves_with_either_table(tmp_path):
    suite_tables.affected_path(tmp_path).parent.mkdir(parents=True)
    suite_tables.affected_path(tmp_path).write_text("a")
    alone = suite_tables.digest(tmp_path)
    suite_tables.weights_path(tmp_path).write_text("w")
    both = suite_tables.digest(tmp_path)
    suite_tables.weights_path(tmp_path).write_text("x")

    assert len({"", alone, both, suite_tables.digest(tmp_path)}) == 4
