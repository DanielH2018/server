"""repo_guards --drop-candidates proposes a guard only when the CI failure survey counted no failure in it.

The tests run the entry point as a subprocess against the fake GitHub `test_ci_failures.py`
uses, so they hold whether `repo_guards` imports `ci_failures` or runs it.

Run: uv run pytest scripts/dev/tests/ci/test_repo_guards_survey.py
"""

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from dev import repo_guards
from lib.proc_testing import fake_bin, run
from lib.repo_paths import REPO

SCRIPT = REPO / "scripts" / "dev" / "repo_guards.py"
FAKE_GITHUB = Path(__file__).with_name("ci_failures_fake_github.txt")

NOW = datetime(2026, 11, 8, 12, tzinfo=UTC)
_FROZEN_CLOCK = (
    "import datetime, runpy, sys\n"
    "epoch = datetime.datetime.fromisoformat(sys.argv[1])\n"
    "class FrozenDate(datetime.date):\n"
    "    @classmethod\n"
    "    def today(cls):\n"
    "        return cls.fromordinal(epoch.date().toordinal())\n"
    "class Frozen(datetime.datetime):\n"
    "    @classmethod\n"
    "    def now(cls, tz=None):\n"
    "        return cls.fromtimestamp(epoch.timestamp(), tz)\n"
    "    @classmethod\n"
    "    def today(cls):\n"
    "        return cls.now()\n"
    "datetime.date = FrozenDate\n"
    "datetime.datetime = Frozen\n"
    "sys.argv = sys.argv[2:]\n"
    "sys.path[0] = sys.argv[0].rpartition('/')[0]\n"
    "runpy.run_path(sys.argv[0], run_name='__main__')\n"
)


def _red_run(
    run_id: int, created: datetime, *modules: str, branch: str = "fix-guard"
) -> dict:
    """A CI run red on its only attempt, its pytest step's summary naming each module."""
    stamp = created.strftime("%Y-%m-%dT%H:%M:%S")
    lines = [
        "##[group]Run uv run pytest",
        "##[endgroup]",
        "=== short test summary info ===",
        *(f"FAILED {m}::test_case - assert 1 == 2" for m in modules),
        "##[error]Process completed with exit code 1.",
    ]

    def step(name: str, number: int, conclusion: str, text: list[str]) -> dict:
        stamped = [f"{stamp}.0000000Z {line}" for line in text]
        stamped[0] = "\ufeff" + stamped[0]
        return {
            "name": name,
            "number": number,
            "conclusion": conclusion,
            "lines": stamped,
        }

    job = {
        "id": run_id + 90_000_000_000,
        "name": "pytest",
        "conclusion": "failure",
        "steps": [
            step("Set up job", 1, "success", ["Job started"]),
            step("Run the suite", 5, "failure", lines),
        ],
    }
    return {
        "id": run_id,
        "name": "CI",
        "event": "pull_request",
        "head_branch": branch,
        "created_at": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "attempts": [{"conclusion": "failure", "jobs": [job]}],
    }


def _report(tmp_path: Path, *runs: dict, flags: tuple[str, ...] = ()) -> str:
    """Run `--drop-candidates --weeks 1` against a fake GitHub holding `runs`; return stdout."""
    fake = f"#!{sys.executable} -IS\n{FAKE_GITHUB.read_text()}"
    stubs = fake_bin(tmp_path / "bin", gh=fake, ghread=fake)
    (stubs / "world.json").write_text(json.dumps(runs))
    argv = [sys.executable, "-c", _FROZEN_CLOCK, NOW.isoformat(), str(SCRIPT)]
    argv += ["--drop-candidates", "--weeks", "1", *flags]
    done = run(argv, cwd=REPO, stub_bin=stubs)
    assert done.returncode == 0, f"exited {done.returncode}: {done.stderr}"
    return done.stdout


def test_cited_counts_a_master_failure_and_not_a_pr_branch_failure(tmp_path):
    """Only a red attempt on master keeps a citing file off the `--cited` list."""
    cited = [p for p in repo_guards.citing_checks() if p.startswith("tests/repo/")]
    on_master, on_pr = cited[:2]
    yesterday = NOW - timedelta(days=1)
    out = _report(
        tmp_path,
        _red_run(46000000003, yesterday, on_master, branch="master"),
        _red_run(46000000004, yesterday, on_pr),
        flags=("--cited",),
    )
    lines = out.splitlines()
    listed = {line.split()[0] for line in lines[1:]}
    assert on_pr in listed
    assert on_master not in listed
    assert lines[0].startswith(
        f"{len(listed)} of {len(repo_guards.citing_checks())} check files"
    )
