"""How the GitHub spend ledger fails: a failed sample, a corrupt file and a second caller.

Run: uv run pytest hosts/components/gh-quota/tests/test_gh_quota_failures.py
"""

import dataclasses
import os
import subprocess

import pytest

from _gh_quota_fakes import SESSION, FakeGh
from gh_quota_cli import render


@pytest.mark.parametrize(
    "fault, value",
    [
        ("fail", OSError("gh is not installed")),
        ("fail", subprocess.CalledProcessError(1, ["gh", "api", "rate_limit"])),
        ("reply", "{}"),
        ("reply", '{"message": "Bad credentials"}'),
        ("reply", '{"resources": null}'),
        ("reply", "[]"),
        ("reply", "not json"),
    ],
    ids=[
        "gh-missing",
        "gh-exits-nonzero",
        "empty",
        "error-body",
        "null-resources",
        "list",
        "not-json",
    ],
)
def test_a_sample_that_gives_no_resources_is_counted_and_the_call_is_recorded(
    recording, fault, value
):
    ledger, clock, gh = recording
    setattr(gh, fault, value)

    ledger.record(["pr", "list"])

    assert ledger.failures() == (1, 0)
    setattr(gh, fault, None)
    clock.t += 31
    (window,) = ledger.windows()
    assert window.sessions == {SESSION: {"pr list": 1}}


def test_a_call_made_while_another_caller_samples_github_is_recorded(recording):
    ledger, _clock, gh = recording
    other = dataclasses.replace(
        ledger, env={"CLAUDE_CODE_SESSION_ID": "other"}, run=FakeGh()
    )
    gh.during_sample = lambda: other.record(["pr", "view"])

    ledger.record(["pr", "list"])

    assert ledger.failures() == (0, 0)
    (window,) = ledger.windows()
    assert window.sessions == {SESSION: {"pr list": 1}, "other": {"pr view": 1}}


def test_record_lets_the_call_through_when_the_ledger_file_is_corrupt(recording):
    ledger, _clock, _gh = recording
    ledger.record(["pr", "list"])
    (path,) = ledger.root.glob("*.sqlite")
    path.write_bytes(
        b"not a database, and longer than a SQLite header needs to be to say so"
    )

    ledger.record(["pr", "list"])

    assert ledger.failures() == (1, 0)


def test_a_failure_log_that_cannot_be_read_is_named_beside_the_count(recording):
    ledger, _clock, gh = recording
    gh.fail = OSError("gh is not installed")
    ledger.record(["pr", "list"])
    # A directory fails the read as another user's private log does, also for root.
    (ledger.root / "failures.4242").mkdir()

    assert ledger.failures() == (1, 1)
    assert "1 ledger failures in" in (line := render([], [], (1, 1), every=False)[-1])
    assert "1 failure logs not readable" in line


def test_a_failure_log_is_readable_by_every_user_whatever_the_umask(recording):
    ledger, _clock, gh = recording
    gh.fail = OSError("gh is not installed")
    old = os.umask(0o077)
    try:
        ledger.record(["pr", "list"])
    finally:
        os.umask(old)
    (log,) = ledger.root.glob("failures.*")
    assert log.stat().st_mode & 0o777 == 0o644
