"""Tests for the `open` planner and the `open` CLI: what gets filed, touched, reopened, refused.

`plan_open` is pure — it is handed the issue matching a fingerprint and returns an outcome
plus gh argv. The CLI tests around it drive `findings.main` against the fakes, so the label
sync and the issue read run for real.

Run: uv run pytest scripts/dev/tests/findings/test_findings_open.py
"""

import subprocess

import pytest
from _findings_fakes import Fakes, aimed_at, make_issue, open_argv
from dev import findings
from dev.findings_lib.issue_model import (
    LABELS,
    claim_comment,
    fingerprint,
    parse_verify_by,
)
from dev.findings_lib.plans import plan_open

_LABELS = ["claude", "operator-only"]
_HOLDER = "worktree-issue-3"
_MATCHING = ("--file", "a.py:1")
_FP = fingerprint("T", "a.py:1")


def test_open_with_no_match_plans_a_create_with_every_label():
    outcome, code, plans = plan_open(
        None, title="T", body="B", labels=_LABELS, fp="f" * 12, source="s"
    )
    assert (outcome, code) == ("created", 0)
    (argv,) = plans
    assert argv[:3] == ["issue", "create", "--title"]
    for lab in _LABELS:
        assert argv[argv.index("--label", argv.index(lab) - 1) + 1] == lab
    body = argv[argv.index("--body") + 1]
    assert (
        body.startswith("B")
        and "Fingerprint: `" + "f" * 12 + "`" in body
        and "Source: s" in body
    )
    assert "--project" not in argv


def test_open_with_verify_by_stores_it_in_the_created_body():
    _, _, plans = plan_open(
        None,
        title="T",
        body="B",
        labels=_LABELS,
        fp="f" * 12,
        source="s",
        verify_by="Run `uv run pytest scripts/dev`; it should pass.",
    )
    body = plans[0][plans[0].index("--body") + 1]
    assert parse_verify_by(body) == "Run `uv run pytest scripts/dev`; it should pass."
    # The section sits before the fingerprint trailer, not after.
    assert body.index("## Verify-by") < body.index("Fingerprint: `")


@pytest.mark.parametrize("label", ["refuted", "accepted"])
def test_open_cli_exits_3_on_a_settled_match(
    label, tmp_path, capsys, issue, make_tools
):
    """Exit 3 is what the review skill reads as 'already decided'; 0 would be silent."""
    settled = issue(3, state="CLOSED", labels=(label,), fp=_FP)
    tools, calls = make_tools(Fakes(issues=[settled]))
    assert findings.main(open_argv(tmp_path, *_MATCHING), tools) == 3
    assert f"#3 {label}" in capsys.readouterr().out
    assert not calls.gh


@pytest.mark.parametrize(
    ("flag", "label"),
    [
        ("--no-vetted-remediation", "no-vetted-remediation"),
        ("--review-leftover", "review-leftover"),
        ("--reserve", "operator-only"),
    ],
)
def test_open_flag_labels_the_issue_it_creates(flag, label, tmp_path, make_tools):
    tools, calls = make_tools()
    assert findings.main(open_argv(tmp_path, flag), tools) == 0
    create = next(c for c in calls.gh if c[:2] == ["issue", "create"])
    assert label in create


@pytest.mark.parametrize(
    ("state", "labels", "added"),
    [("OPEN", (), 1), ("CLOSED", (), 1), ("OPEN", ("review-leftover",), 0)],
    ids=["open", "closed-and-reopened", "already-labelled"],
)
def test_open_review_leftover_labels_the_issue_the_dedup_matched(
    state, labels, added, tmp_path, issue, make_tools
):
    """The fix round filed it first, so the leftover re-file matches; a touch drops the flag."""
    tools, calls = make_tools(
        Fakes(issues=[issue(3, state=state, labels=labels, fp=_FP)])
    )
    argv = open_argv(tmp_path, *_MATCHING, "--review-leftover")
    assert findings.main(argv, tools) == 0
    add = ["issue", "edit", "3", "--add-label", "review-leftover"]
    assert calls.gh.count(add) == added
    assert (["issue", "reopen", "3"] in calls.gh) == (state == "CLOSED")


def test_open_cli_says_when_a_match_drops_no_vetted_remediation(
    tmp_path, capsys, issue, make_tools
):
    tools, calls = make_tools(Fakes(issues=[issue(3, fp=_FP)]))
    argv = open_argv(tmp_path, *_MATCHING, "--no-vetted-remediation")
    assert findings.main(argv, tools) == 0
    assert "#3 matched without `no-vetted-remediation`" in capsys.readouterr().err
    add = ["issue", "edit", "3", "--add-label", "no-vetted-remediation"]
    assert add not in calls.gh


def test_open_cli_regression_puts_its_paragraph_in_the_reopened_body(
    tmp_path, issue, make_tools
):
    detail = "Alert fired 9 times.\n\nRegression: 9 since it closed on 2026-12-01."
    closed = issue(3, state="CLOSED", fp=_FP)
    closed["body"] = closed["body"].replace("review-2026-08-15", "backprop")
    tools, calls = make_tools(Fakes(issues=[closed]))
    argv = open_argv(tmp_path, *_MATCHING, "--source", "backprop", body=detail)
    assert findings.main(argv, tools) == 0
    edit = next(
        c for c in calls.gh if c[:3] == ["issue", "edit", "3"] and "--body" in c
    )
    assert "Regression: 9 since it closed" in edit[edit.index("--body") + 1]


@pytest.mark.parametrize("holders", [[_HOLDER], []], ids=["claimed", "unclaimed"])
def test_open_cli_reopen_releases_a_claim_the_closed_issue_still_carries(
    holders, tmp_path, issue, make_tools
):
    """A PR body's `Closes #<n>` closes the issue with no release comment, so the claim would
    come back live. The release goes first: a rerun on an issue already reopened posts none.
    """
    held = [claim_comment(h, "t") for h in holders]
    closed = issue(3, state="CLOSED", fp=_FP, comments=held)
    tools, calls = make_tools(Fakes(issues=[closed]))
    assert findings.main(open_argv(tmp_path, *_MATCHING), tools) == 0
    before_reopen = calls.gh[: calls.gh.index(["issue", "reopen", "3"])]
    released = [c[-1] for c in calls.gh if "Released: `" in c[-1]]
    assert released == [c[-1] for c in before_reopen if "Released: `" in c[-1]]
    assert len(released) == len(holders)
    assert all(f"Released: `{_HOLDER}`" in body for body in released)


def test_open_cli_prints_the_created_number(tmp_path, capsys, make_tools):
    tools, _ = make_tools()
    assert findings.main(open_argv(tmp_path), tools) == 0
    assert "#42 created" in capsys.readouterr().out


def _mutations(calls) -> list[str]:
    return [
        c[3]
        for c in calls.gh_json
        if c[:2] == ["api", "graphql"] and c[3].startswith("query=mutation")
    ]


def test_open_cli_fills_the_domain_a_matched_issue_lacks(tmp_path, make_tools):
    matched = {
        **make_issue(3, fp=fingerprint("T", None)),
        "fields": {"Severity": "High"},
        "issueType": {"name": "Improvement"},
    }
    tools, calls = make_tools(Fakes(issues=[matched], view=matched))
    assert findings.main(open_argv(tmp_path, "--domain", "cicd"), tools) == 0
    [write] = _mutations(calls)
    assert '"o_cicd"' in write
    assert '"o_Low"' not in write and "issueTypeId" not in write


def test_open_cli_fills_the_type_and_severity_a_matched_issue_lacks(
    tmp_path, make_tools
):
    matched = make_issue(3, fp=fingerprint("T", None))
    tools, calls = make_tools(Fakes(issues=[matched], view=matched))
    assert findings.main(open_argv(tmp_path), tools) == 0
    [write] = _mutations(calls)
    assert 'issueTypeId: "IT_Gap"' in write and '"o_Low"' in write


@pytest.mark.parametrize("severity", [{}, {"Severity": "Low"}], ids=["half", "whole"])
def test_open_cli_repairs_the_date_only_of_an_issue_whose_first_write_failed(
    severity, tmp_path, capsys, make_tools
):
    matched = {**make_issue(3, fp=fingerprint("T", None)), "fields": severity}
    tools, calls = make_tools(Fakes(issues=[matched], view=matched))
    argv = open_argv(tmp_path, "--not-before", "2027-02-01")
    assert findings.main(argv, tools) == 0
    written = any("2027-02-01" in write for write in _mutations(calls))
    hint = "findings.py defer 3 --until 2027-02-01" in capsys.readouterr().err
    assert (written, hint) == ((False, True) if severity else (True, False))


# --repo: filing into another repo's register

_OTHER = "DanielH2018/dotfiles"


def _commands(calls):
    """The `gh <noun> <verb>` pair of every recorded call, reads and writes alike."""
    return {" ".join(c[:2]) for c in calls.gh + calls.gh_json}


def test_open_cli_with_repo_aims_every_read_and_write_there(tmp_path, make_tools):
    """A dedup read against this repo while the create went elsewhere would re-file the
    finding on every run, so the reads carry the flag as well as the writes."""
    tools, calls = make_tools(Fakes(labels=set(LABELS) - {"claude"}))
    assert findings.main(open_argv(tmp_path, "--repo", _OTHER), tools) == 0
    assert {"label list", "issue list", "label create", "issue create"} <= _commands(
        calls
    )
    assert aimed_at(calls, _OTHER)


def test_open_cli_dry_run_with_repo_prints_the_repo(tmp_path, capsys, make_tools):
    """`run` prints the plan without reaching `tools`, so the flag has to be in the plan."""
    tools, calls = make_tools()
    argv = open_argv(tmp_path, "--repo", _OTHER, "--dry-run")
    assert findings.main(argv, tools) == 0
    out = capsys.readouterr().out
    assert out.startswith("gh issue create") and f"--repo {_OTHER}\n" in out
    assert not calls.gh


def test_open_propagates_a_create_failure(tmp_path, make_tools):
    other = subprocess.CalledProcessError(1, "gh", stderr="HTTP 422: label not found")
    tools, _ = make_tools(Fakes(gh_errors={"issue create": other}))
    assert findings.main(open_argv(tmp_path), tools) == 1


def test_open_creates_a_missing_label_before_the_issue(tmp_path, make_tools):
    tools, calls = make_tools(Fakes(labels=set(LABELS) - {"claude"}))
    assert findings.main(open_argv(tmp_path), tools) == 0
    assert calls.gh[0][:3] == ["label", "create", "claude"]
    assert calls.gh[1][:2] == ["issue", "create"]


def test_a_gh_timeout_exits_1(tmp_path, capsys, make_tools):
    slow = subprocess.TimeoutExpired("gh", 60)
    tools, calls = make_tools(Fakes(json_errors={"issue list": slow}))
    assert findings.main(open_argv(tmp_path), tools) == 1
    assert "gh failed:" in capsys.readouterr().err
    # Which read timed out: `cmd_open` syncs labels first, and that one answered.
    assert [argv[:2] for argv in calls.gh_json] == [
        ["label", "list"],
        ["issue", "list"],
    ]
