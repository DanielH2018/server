"""The GitHub spend ledger, against a temporary directory, a fake clock and a fake `gh`.

Run: uv run pytest hosts/components/gh-quota/tests/test_gh_quota.py
"""

import dataclasses
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from gh_quota import Ledger, classify, session_key
from gh_quota_cli import main

from _gh_quota_fakes import RESET, SESSION, identity_of, make_ledger


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["pr", "list", "--state", "open"], ("graphql", "pr list")),
        (["run", "view", "4567", "--log-failed"], ("core", "run view")),
        (
            ["api", "graphql", "-f", "query={ viewer { login } }"],
            ("graphql", "api graphql"),
        ),
        (["api", "--jq", ".x", "graphql"], ("graphql", "api graphql")),
        (
            ["api", "graphql", "-f", "query=mutation { addComment(input: {}) { id } }"],
            ("graphql", "api mutation"),
        ),
        (
            ["api", "repos/o/r/pulls", "--paginate"],
            ("core", "api rest repos/{o}/{r}/pulls"),
        ),
        (
            ["api", "repos/o/r/commits/0123abcd4567/check-runs?per_page=100"],
            ("core", "api rest repos/{o}/{r}/commits/{sha}/check-runs"),
        ),
        (
            ["api", "/repos/o/r/actions/runs/9876/jobs"],
            ("core", "api rest repos/{o}/{r}/actions/runs/{n}/jobs"),
        ),
        (["api", "orgs/acme/packages"], ("core", "api rest orgs/{o}/packages")),
        (
            ["api", "repos/o/r/issues/1/comments", "-f", "body=hi"],
            ("core", "api write"),
        ),
        (["api", "-XDELETE", "repos/o/r/git/refs/heads/x"], ("core", "api write")),
        (
            ["api", "-X", "GET", "search/issues", "-f", "q=is:open"],
            ("core", "api rest search/issues"),
        ),
        (["api", "rate_limit", "--jq", ".resources.core.reset"], None),
        (["auth", "token"], None),
        (["--version"], None),
    ],
)
def test_classify_names_the_bucket_and_the_call_class(argv, expected):
    assert classify(argv) == expected


def test_a_call_is_counted_against_the_claude_session_before_the_service(
    tmp_path: Path,
):
    service = tmp_path / "service"
    service.write_text("0::/system.slice/claude-land@8705.service\n")
    login = tmp_path / "login"
    login.write_text("0::/user.slice/user-1000.slice/session-12.scope\n")

    assert session_key({"CLAUDE_CODE_SESSION_ID": SESSION}, service) == SESSION
    assert session_key({}, service) == "claude-land@8705.service"
    assert session_key({}, login) == "operator"
    assert session_key({}, tmp_path / "missing") == "operator"


def test_record_counts_each_call_against_its_session(recording):
    ledger, _clock, gh = recording
    gh.core_used = 7
    for _ in range(3):
        ledger.record(["issue", "list", "--label", "claude"])
    ledger.record(["pr", "view", "123"])
    ledger.record(["run", "list"])
    ledger.record(["auth", "status"])

    graphql, core = ledger.windows()
    assert (graphql.bucket, graphql.reset, graphql.used) == ("graphql", RESET, 100)
    assert graphql.sessions == {SESSION: {"issue list": 3, "pr view": 1}}
    assert (core.bucket, core.reset, core.used) == ("core", RESET + 60, 7)
    assert core.sessions == {SESSION: {"run list": 1}}


def test_record_writes_nothing_when_the_host_does_not_record(tmp_path: Path):
    ledger, _clock, _gh = make_ledger(tmp_path, "off", {})

    ledger.record(["pr", "list"])

    assert list(ledger.root.iterdir()) == []


def test_a_call_under_pytest_records_nothing_where_the_host_records(tmp_path: Path):
    # fact: docs/deploy/ci/github-quota.md#A ledger the three owners call
    ledger, _clock, _gh = make_ledger(tmp_path, "record", {"PYTEST_VERSION": "9.2.0"})

    ledger.record(["pr", "list"])

    assert ledger.mode() == "off"
    assert list(ledger.root.iterdir()) == []


def test_github_is_sampled_once_per_interval(recording):
    ledger, clock, gh = recording
    ledger.record(["pr", "list"])

    clock.t += 29
    gh.graphql_used = 180
    ledger.record(["pr", "list"])
    (window,) = ledger.windows()
    assert window.used == 100

    clock.t += 2
    ledger.record(["pr", "list"])
    (window,) = ledger.windows()
    assert window.used == 180


def test_a_reset_reported_seconds_later_is_the_same_window(recording):
    ledger, clock, gh = recording
    ledger.record(["pr", "list"])

    clock.t += 31
    gh.graphql_reset = RESET + 45
    gh.graphql_used = 180
    ledger.record(["pr", "list"])

    (window,) = ledger.windows()
    assert (window.reset, window.used) == (RESET, 180)


def test_status_and_new_calls_follow_the_freshest_sample_not_the_latest_reset(
    recording,
):
    ledger, clock, gh = recording
    gh.graphql_reset, gh.graphql_used = RESET + 1260, 1853
    ledger.record(["pr", "list"])

    clock.t += 31
    gh.graphql_reset, gh.graphql_used = RESET, 2219
    ledger.record(["pr", "list"])
    ledger.record(["pr", "view"])

    (window,) = ledger.windows()
    assert (window.reset, window.used) == (RESET, 2219)
    (path,) = ledger.root.glob("*.sqlite")
    with closing(sqlite3.connect(path)) as db:
        spend = db.execute(
            "SELECT window, argv_class, n FROM spend ORDER BY window, argv_class"
        ).fetchall()
    assert spend == [
        (RESET, "pr list", 1),
        (RESET, "pr view", 1),
        (RESET + 1260, "pr list", 1),
    ]


def test_two_logins_of_one_uid_are_counted_in_separate_ledgers(recording):
    operator, _clock, gh = recording
    gh.logins["/home/agent/gh"] = "gho_agent"
    agent = dataclasses.replace(
        operator,
        env={"CLAUDE_CODE_SESSION_ID": "agent", "GH_CONFIG_DIR": "/home/agent/gh"},
    )

    operator.record(["pr", "list"])
    gh.graphql_reset = RESET + 900
    agent.record(["pr", "list"])
    agent.record(["issue", "list"])

    calls = {
        w.identity: {session: sum(n.values()) for session, n in w.sessions.items()}
        for w in operator.windows()
        if w.bucket == "graphql"
    }
    assert calls == {
        identity_of("gho_operator"): {SESSION: 1},
        identity_of("gho_agent"): {"agent": 2},
    }


def test_a_callers_token_never_lands_in_the_ledger(tmp_path: Path):
    """Every user of the host can read the ledger."""
    token = "ghp_notarealtoken"
    ledger, _clock, _gh = make_ledger(tmp_path, "record", {"GH_TOKEN": token})

    ledger.record(["pr", "list"])

    written = b"".join(path.read_bytes() for path in ledger.root.iterdir())
    assert b"pr list" in written
    assert token.encode() not in written


def test_a_caller_whose_gh_has_no_token_gets_a_ledger_named_by_uid(tmp_path: Path):
    ledger, _clock, gh = make_ledger(tmp_path, "record", {})
    gh.logins.clear()

    ledger.record(["pr", "list"])

    (path,) = ledger.root.glob("*.sqlite")
    assert path.name.startswith(f"uid-{os.getuid()}@")


def _with_builder_token(ledger: Ledger) -> Ledger:
    return dataclasses.replace(
        ledger, env={"GH_TOKEN": "builder-token", "CLAUDE_CODE_SESSION_ID": "builder"}
    )


def test_tokens_whose_windows_share_a_reset_report_one_window(recording):
    operator, clock, gh = recording
    builder = _with_builder_token(operator)
    operator.record(["pr", "list"])
    operator.record(["pr", "view", "1"])
    clock.t += 31
    gh.graphql_reset, gh.graphql_used = RESET + 30, 140
    builder.record(["pr", "list"])

    (window,) = operator.windows()

    assert window.identities == tuple(
        sorted((identity_of("gho_operator"), identity_of("builder-token")))
    )
    assert (window.used, window.recorded, window.beyond) == (140, 3, 137)
    assert window.sessions == {
        SESSION: {"pr list": 1, "pr view": 1},
        "builder": {"pr list": 1},
    }


def test_a_later_sample_counting_less_is_another_users_window(recording):
    operator, clock, gh = recording
    builder = _with_builder_token(operator)
    operator.record(["pr", "list"])
    clock.t += 31
    gh.graphql_reset, gh.graphql_used = RESET + 30, 60
    builder.record(["pr", "list"])

    windows = builder.windows()

    assert sorted((w.identity, w.used) for w in windows) == sorted(
        [(identity_of("gho_operator"), 100), (identity_of("builder-token"), 60)]
    )


def test_status_prints_recent_writes_against_the_secondary_limits(recording, capsys):
    ledger, clock, _gh = recording
    for _ in range(3):
        ledger.record(["pr", "create", "--fill"])
    clock.t += 61
    ledger.record(["issue", "comment", "9", "--body", "x"])
    ledger.record(["pr", "view", "123"])
    clock.t += 3540
    ledger.record(["pr", "merge", "123"])

    assert main(["status"], ledger) == 0

    identity = identity_of("gho_operator")
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"{identity} writes: 1/80 in the last minute, 2/500 in the last hour"
    )
