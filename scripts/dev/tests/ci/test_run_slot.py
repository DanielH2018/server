"""`run_slot.py` runs any command in a test slot and names the slots' holders.

Run: uv run pytest scripts/dev/tests/ci/test_run_slot.py
"""

import os
import sys

import pytest

from dev import run_slot
from lib import run_slots
from lib.exit_codes import USAGE_ERROR


@pytest.fixture(autouse=True)
def _own_slots(tmp_path, monkeypatch):
    monkeypatch.setenv(run_slots.DIR_ENV, str(tmp_path))


def test_the_commands_exit_code_is_the_scripts():
    assert run_slot.main(["--", sys.executable, "-c", "raise SystemExit(3)"]) == 3


def test_a_command_that_does_not_exist_exits_127(capsys):
    assert run_slot.main(["--", "no-such-command-here"]) == 127
    assert "no-such-command-here" in capsys.readouterr().err


def test_status_names_the_process_that_holds_a_slot(capsys):
    with run_slots.hold(print):
        assert run_slot.main(["--status"]) == 0
    count, holder = capsys.readouterr().out.splitlines()
    assert count.startswith("1 of ")
    assert holder.startswith(f"  pid {os.getpid()} in ")


@pytest.mark.parametrize("argv", [[], ["--status", "--", "true"]])
def test_neither_or_both_modes_is_a_usage_error(argv):
    with pytest.raises(SystemExit) as stopped:
        run_slot.main(argv)
    assert stopped.value.code == USAGE_ERROR
