"""What homelab-retry@ does with a failed unit: run it again, and page only if that fails too.

Run: uv run pytest hosts/lib/tests/components/test_retry_unit.py
"""

import os
import shlex

import pytest
from _helpers import REPO

from lib.proc_testing import fake_bin, run

UNIT = REPO / "hosts/components/failure-alert/units/homelab-retry@.service"
JOB = "homelab-job.service"


@pytest.mark.parametrize(
    ("second_run", "pages"),
    [
        pytest.param(0, [], id="one-failure"),
        pytest.param(
            1, [f"start --no-block homelab-alert@{JOB}.service"], id="lasting"
        ),
    ],
)
def test_a_failed_unit_pages_only_when_its_second_run_fails(
    tmp_path, second_run, pages
):
    [line] = [
        row.removeprefix("ExecStart=")
        for row in UNIT.read_text().splitlines()
        if row.startswith("ExecStart=")
    ]
    argv = [arg.replace("$$", "$").replace("%i", JOB) for arg in shlex.split(line)]
    calls = tmp_path / "calls"
    stub = f'echo "$*" >>"{calls}"\ncase "$*" in "start {JOB}") exit {second_run} ;; esac\n'
    done = run(
        argv, env=dict(os.environ), stub_bin=fake_bin(tmp_path / "bin", systemctl=stub)
    )
    assert done.returncode == 0
    assert calls.read_text().splitlines() == [f"start {JOB}", *pages]
