"""`run_slot.py` runs any command in a test slot and names the slots' holders.

Run: uv run pytest scripts/dev/tests/ci/test_run_slot.py
"""

import sys

import pytest

from dev import run_slot
from lib import run_slots


@pytest.fixture(autouse=True)
def _own_slots(tmp_path, monkeypatch):
    monkeypatch.setenv(run_slots.DIR_ENV, str(tmp_path))


def test_the_commands_exit_code_is_the_scripts():
    assert run_slot.main(["--", sys.executable, "-c", "raise SystemExit(3)"]) == 3
