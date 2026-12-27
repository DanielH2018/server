"""`fanout.py {place,probe,review,stats}` from outside the repo.

Each command runs as a subprocess from a directory outside the repo, because a directly
invoked script gets only its own directory on `sys.path` and the suite's `pythonpath` would
hide a missing bootstrap.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_entrypoint.py
"""

import subprocess
import sys
from pathlib import Path

import pytest

from dev import fanout

DEV = Path(__file__).resolve().parents[2]


def run(script: str, *argv: str, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(DEV / script), *argv],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=cwd,
    )


@pytest.mark.parametrize("command", sorted(fanout.MODULES))
def test_every_command_prints_its_own_help_from_outside_the_repo(command, tmp_path):
    done = run("fanout.py", command, "--help", cwd=tmp_path)
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.startswith(f"usage: fanout.py {command} ")
