"""Take a test slot for every pytest run on daniel-box, and say how long the run waited.

Registered as a plugin from `addopts` in pyproject.toml, so it covers each run of this repo's
suite: a session's, a commit hook's, a fan-out batch's, a landing's host tests and a cron's.
`scripts/lib/run_slots.py` owns the slots and the rule.

The wait is on stderr as it happens. The summary repeats it, because a session often pipes a run
through `tail` and reads only the last lines.

Run: uv run pytest tests/repo/suite/test_slot_gate.py
"""

import sys

import pytest

from lib import run_slots

_WAITED = pytest.StashKey[float]()


def _say(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_cmdline_main(config: pytest.Config):
    """Hold a slot around the whole run, collection included."""
    option = config.option
    if option.help or option.version or option.collectonly:
        return (yield)
    with run_slots.hold(_say) as waited:
        config.stash[_WAITED] = waited
        return (yield)


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter, config: pytest.Config
) -> None:
    waited = config.stash.get(_WAITED, 0.0)
    if waited:
        terminalreporter.write_line(f"waited {waited:.0f}s for a test slot")
