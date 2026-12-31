"""`affected_lib/record.py` against a real `strace` run of a real module.

The parser and the launcher are only worth anything against what the kernel reports, so this
test runs `strace` itself. It needs `strace` on the host, and it skips under
`affected_tests.py record`: a process already under ptrace cannot start a tracer of its own.
That skip leaves this module with no row, so the selection picks it on every pull request. It
lives apart from `test_affected_record.py` so that module keeps its row. In CI it runs in the
`tables` job of `.github/workflows/pytest-sweep.yml` alone, before that job records.

Run: uv run pytest scripts/dev/tests/ci/test_affected_record_traced.py
"""

import os
import shutil
from pathlib import Path

import pytest
from dev.affected_lib import record, table
from lib.facts.citations import tracked_files
from lib.git import git_stdout

from _helpers import REPO

TRACE_TEST = "scripts/dev/tests/ci/test_affected_trace.py"
TABLE_TEST = "scripts/dev/tests/ci/test_affected_table.py"
# Imports `_k8s_render` and renders traefik's templates alone.
RENDERS_ONE_ROLE = "tests/services/traefik/test_traefik_acme_permissions.py"
# Reads the cluster pins with `git grep` and `git show` at HEAD.
READS_HEAD = "scripts/validate/tests/pins/test_validate_cluster_pins.py"


def _already_traced() -> bool:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("TracerPid:"):
            return line.split()[1] != "0"
    return False


pytestmark = [
    pytest.mark.skipif(
        shutil.which("strace") is None, reason="needs strace on the host"
    ),
    pytest.mark.skipif(
        "CI" in os.environ and os.environ.get("GITHUB_JOB") != "tables",
        reason="in CI only the nightly tables job, which records, runs it",
    ),
    pytest.mark.skipif(
        _already_traced(), reason="already traced, strace cannot attach"
    ),
]


def _record(module: str) -> table.Row:
    tracked = tracked_files(REPO)
    git_dir = git_stdout("rev-parse", "--absolute-git-dir", cwd=REPO)
    row = record.record_module(module, REPO, tracked, git_dir)
    assert isinstance(row, table.Row), row
    return row


def test_a_traced_run_records_what_the_module_read():
    row = _record(TRACE_TEST)

    assert {
        TRACE_TEST,
        "scripts/dev/affected_lib/trace.py",
        "pyproject.toml",
    } <= row.files
    assert TABLE_TEST not in row.files
    # pytest's collector and the import system listed these two, and the module did not.
    assert not {"scripts/dev/tests", "scripts/dev"} & row.dirs
    assert "scripts/dev/tests/__init__.py" in row.missing
    assert not row.tree


def test_a_module_that_renders_one_role_reads_no_other_roles_files():
    row = _record(RENDERS_ONE_ROLE)

    assert "k8s/roles/traefik/defaults/main.yml" in row.files
    assert "k8s/roles/tft-assistant/defaults/main.yml" not in row.files


def test_a_change_to_a_file_a_module_read_at_head_selects_it():
    pin = "k8s/roles/system-upgrade/defaults/main.yml"
    row = _record(READS_HEAD)

    assert pin in row.files
    assert "docs/deploy/deploying.md" not in row.files
    selection = table.select(
        table.Table(rows={READS_HEAD: row}),
        [("M", pin)],
        [READS_HEAD],
        tracked_files(REPO),
    )
    assert selection.modules == [READS_HEAD] and not selection.full, selection.reason
