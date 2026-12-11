"""Tests for the `open` planner and the `open` CLI: what gets filed, touched, reopened, refused.

`plan_open` is pure — it is handed the issue matching a fingerprint and returns an outcome
plus gh argv. The CLI tests around it drive `findings.main` against the fakes, so the label
sync and the issue read run for real.

Run: uv run pytest scripts/dev/tests/findings/test_findings_open.py
"""

import subprocess

import pytest
from _findings_fakes import Fakes, aimed_at, build_tools, make_issue, typed
from dev import findings
from dev.findings_lib.issue_model import (
    LABELS,
    NO_REOPEN,
    claim_comment,
    fingerprint,
    parse_verify_by,
)
from dev.findings_lib.plans import plan_open

_LABELS = ["claude", "manual"]
_HOLDER = "worktree-issue-3"


def _open_argv(body):
    return [
        "open",
        "--title",
        "T",
        "--body-file",
        str(body),
        "--severity",
        "low",
        "--kind",
        "gap",
    ]


# --- the planner ------------------------------------------------------------------------------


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


def test_open_with_an_open_match_touches_instead_of_creating(issue):
    existing = issue(3, fp="f" * 12)
    outcome, code, plans = plan_open(
        typed(existing), title="T", body="B", labels=_LABELS, fp="f" * 12, source="s"
    )
    assert (outcome, code) == ("touched", 0)
    assert all(argv[:2] != ["issue", "create"] for argv in plans)
    assert plans[0][:3] == ["issue", "comment", "3"]


def test_open_with_a_refuted_match_refuses_and_plans_nothing(issue):
    existing = issue(3, state="CLOSED", labels=("refuted",), fp="f" * 12)
    outcome, code, plans = plan_open(
        typed(existing), title="T", body="B", labels=_LABELS, fp="f" * 12, source="s"
    )
    assert (outcome, code, plans) == ("refuted", 3, [])


def test_open_with_an_accepted_match_refuses_and_plans_nothing(issue):
    """The accepting half of the pair below: an accepted trade-off is never re-filed."""
    existing = issue(3, state="CLOSED", labels=("accepted",), fp="f" * 12)
    outcome, code, plans = plan_open(
        typed(existing), title="T", body="B", labels=_LABELS, fp="f" * 12, source="s"
    )
    assert (outcome, code, plans) == ("accepted", 3, [])


def test_open_with_a_fixed_match_reopens_then_comments(issue):
    existing = issue(3, state="CLOSED", fp="f" * 12)
    outcome, code, plans = plan_open(
        typed(existing), title="T", body="B", labels=_LABELS, fp="f" * 12, source="s"
    )
    assert (outcome, code) == ("reopened", 0)
    assert plans[0][:3] == ["issue", "reopen", "3"]
    assert plans[1][:3] == ["issue", "comment", "3"]
    assert "regression" in plans[1][plans[1].index("--body") + 1].lower()


def test_a_reopen_by_the_filing_source_rewrites_the_detail_before_reopening(issue):
    existing = issue(3, state="CLOSED", fp="f" * 12)
    _, _, plans = plan_open(
        typed(existing),
        title="T",
        body="Regression: 5 since it closed.",
        labels=_LABELS,
        fp="f" * 12,
        source="review-2026-08-15",
    )
    assert [argv[:3] for argv in plans[:2]] == [
        ["issue", "edit", "3"],
        ["issue", "reopen", "3"],
    ]
    edited = plans[0][plans[0].index("--body") + 1]
    assert edited.startswith("Regression: 5 since it closed.")
    assert "Fingerprint: `" + "f" * 12 + "`" in edited


def test_open_adds_the_no_vetted_remediation_label():
    _, _, plans = plan_open(
        None,
        title="T",
        body="B",
        labels=_LABELS + ["no-vetted-remediation"],
        fp="f" * 12,
        source="s",
    )
    assert "no-vetted-remediation" in plans[0]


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


def test_open_without_verify_by_stores_no_section():
    _, _, plans = plan_open(
        None, title="T", body="B", labels=_LABELS, fp="f" * 12, source="s"
    )
    body = plans[0][plans[0].index("--body") + 1]
    assert parse_verify_by(body) is None


# --- the CLI ----------------------------------------------------------------------------------


def test_open_cli_exits_3_on_refuted(tmp_path, issue, make_tools):
    body = tmp_path / "b.md"
    body.write_text("B")
    fp = fingerprint("T", "a.py:1")
    refuted = issue(3, state="CLOSED", labels=("refuted",), fp=fp)
    tools, calls = make_tools(Fakes(issues=[refuted]))
    argv = [*_open_argv(body), "--file", "a.py:1"]
    assert findings.main(argv, tools) == 3
    assert not calls.gh


def test_open_review_leftover_applies_the_label(tmp_path, make_tools):
    body = tmp_path / "b.md"
    body.write_text("B")
    tools, calls = make_tools(Fakes(issues=[]))
    assert findings.main([*_open_argv(body), "--review-leftover"], tools) == 0
    create = next(c for c in calls.gh if c[:2] == ["issue", "create"])
    assert "review-leftover" in create


def test_open_review_leftover_labels_an_open_issue_the_dedup_matched(
    tmp_path, issue, make_tools
):
    """The fix round filed it first, so the leftover re-file matches; a touch drops the flag."""
    body = tmp_path / "b.md"
    body.write_text("B")
    fp = fingerprint("T", "a.py:1")
    argv = [*_open_argv(body), "--file", "a.py:1", "--review-leftover"]
    add = ["issue", "edit", "3", "--add-label", "review-leftover"]

    tools, calls = make_tools(Fakes(issues=[issue(3, fp=fp)]))
    assert findings.main(argv, tools) == 0
    assert add in calls.gh

    labelled = issue(3, labels=("review-leftover",), fp=fp)
    tools, calls = make_tools(Fakes(issues=[labelled]))
    assert findings.main(argv, tools) == 0
    assert add not in calls.gh


def test_open_review_leftover_labels_a_fixed_issue_it_reopens(
    tmp_path, issue, make_tools
):
    body = tmp_path / "b.md"
    body.write_text("B")
    fixed = issue(3, state="CLOSED", fp=fingerprint("T", "a.py:1"))
    tools, calls = make_tools(Fakes(issues=[fixed]))
    argv = [*_open_argv(body), "--file", "a.py:1", "--review-leftover"]
    assert findings.main(argv, tools) == 0
    assert ["issue", "reopen", "3"] in calls.gh
    assert ["issue", "edit", "3", "--add-label", "review-leftover"] in calls.gh


def test_open_cli_says_when_a_match_drops_no_vetted_remediation(
    tmp_path, capsys, issue, make_tools
):
    body = tmp_path / "b.md"
    body.write_text("B")
    matched = issue(3, fp=fingerprint("T", "a.py:1"))
    tools, calls = make_tools(Fakes(issues=[matched]))
    argv = [*_open_argv(body), "--file", "a.py:1", "--no-vetted-remediation"]
    assert findings.main(argv, tools) == 0
    assert "#3 matched without `no-vetted-remediation`" in capsys.readouterr().err
    assert [
        "issue",
        "edit",
        "3",
        "--add-label",
        "no-vetted-remediation",
    ] not in calls.gh


def test_open_cli_exits_3_on_accepted(tmp_path, capsys, issue, make_tools):
    """Exit 3 is what the review skill reads as 'already decided'; 0 would be silent."""
    body = tmp_path / "b.md"
    body.write_text("B")
    fp = fingerprint("T", "a.py:1")
    accepted = issue(3, state="CLOSED", labels=("accepted",), fp=fp)
    tools, calls = make_tools(Fakes(issues=[accepted]))
    argv = [*_open_argv(body), "--file", "a.py:1"]
    assert findings.main(argv, tools) == 3
    assert "#3 accepted" in capsys.readouterr().out
    assert not calls.gh


def test_open_cli_regression_puts_its_paragraph_in_the_reopened_body(
    tmp_path, issue, make_tools
):
    body = tmp_path / "b.md"
    body.write_text(
        "Alert fired 9 times.\n\nRegression: 9 since it closed on 2026-12-01."
    )
    fp = fingerprint("T", "a.py:1")
    closed = issue(3, state="CLOSED", fp=fp)
    closed["body"] = closed["body"].replace("review-2026-08-15", "backprop")
    tools, calls = make_tools(Fakes(issues=[closed]))
    argv = [*_open_argv(body), "--file", "a.py:1", "--source", "backprop"]
    assert findings.main(argv, tools) == 0
    edit = next(
        c for c in calls.gh if c[:3] == ["issue", "edit", "3"] and "--body" in c
    )
    assert "Regression: 9 since it closed" in edit[edit.index("--body") + 1]


def test_open_cli_reopen_releases_a_claim_the_closed_issue_still_carries(
    tmp_path, issue, make_tools
):
    """The closing mechanism the spec names is the PR body's `Closes #<n>`, which GitHub
    honours directly — it posts no release comment.
    `plan_open` then reopens that issue for a later re-observation, and the stale claim
    comes back LIVE: it blocks `claim` and withholds the issue from `next` for as long as
    the claiming worktree exists, which for an orchestrator can be a long time.
    """
    body = tmp_path / "b.md"
    body.write_text("B")
    fp = fingerprint("T", "a.py:1")
    closed = issue(
        3,
        state="CLOSED",
        fp=fp,
        comments=[claim_comment(_HOLDER, None, "t")],
    )
    tools, calls = make_tools(Fakes(issues=[closed]))
    argv = [*_open_argv(body), "--file", "a.py:1"]
    assert findings.main(argv, tools) == 0
    assert ["issue", "reopen", "3"] in calls.gh
    assert any(f"Released: `{_HOLDER}`" in a for c in calls.gh for a in c)


def test_open_cli_reopen_writes_no_release_when_nothing_holds_the_issue(
    tmp_path, issue, make_tools
):
    """The rejecting half: an unclaimed reopen posts the regression note and nothing else."""
    body = tmp_path / "b.md"
    body.write_text("B")
    fp = fingerprint("T", "a.py:1")
    tools, calls = make_tools(Fakes(issues=[issue(3, state="CLOSED", fp=fp)]))
    argv = [*_open_argv(body), "--file", "a.py:1"]
    assert findings.main(argv, tools) == 0
    assert ["issue", "reopen", "3"] in calls.gh
    assert not any("Released: `" in a for c in calls.gh for a in c)


def test_open_cli_prints_the_created_number(tmp_path, capsys, make_tools):
    body = tmp_path / "b.md"
    body.write_text("B")
    tools, _ = make_tools()
    assert findings.main(_open_argv(body), tools) == 0
    assert "#42 created" in capsys.readouterr().out


# --- the kind is the issue type -------------------------------------------------------------


def _mutations(calls) -> list[str]:
    return [
        c[3]
        for c in calls.gh_json
        if c[:2] == ["api", "graphql"] and c[3].startswith("query=mutation")
    ]


def test_open_cli_types_the_new_issue_and_labels_no_kind(tmp_path, make_tools):
    body = tmp_path / "b.md"
    body.write_text("B")
    tools, calls = make_tools()
    assert findings.main(_open_argv(body), tools) == 0
    create = next(c for c in calls.gh if c[:2] == ["issue", "create"])
    assert not any(a.startswith("kind/") for a in create)
    [write] = _mutations(calls)
    assert 'issueTypeId: "IT_Gap"' in write and '"o_Low"' in write


def test_open_cli_writes_the_domain_into_the_field_and_labels_no_domain(
    tmp_path, make_tools
):
    body = tmp_path / "b.md"
    body.write_text("B")
    tools, calls = make_tools()
    assert findings.main(_open_argv(body) + ["--domain", "network"], tools) == 0
    create = next(c for c in calls.gh if c[:2] == ["issue", "create"])
    assert not any(a.startswith("domain/") for a in create)
    [write] = _mutations(calls)
    assert '"IF_dom"' in write and '"o_network"' in write


def test_open_cli_fills_the_domain_a_matched_issue_lacks(tmp_path, make_tools):
    body = tmp_path / "b.md"
    body.write_text("B")
    matched = {
        **make_issue(3, fp=fingerprint("T", None)),
        "fields": {"Severity": "High"},
        "issueType": {"name": "Improvement"},
    }
    tools, calls = make_tools(Fakes(issues=[matched], view=matched))
    assert findings.main(_open_argv(body) + ["--domain", "cicd"], tools) == 0
    [write] = _mutations(calls)
    assert '"o_cicd"' in write and '"o_Low"' not in write


def test_open_cli_fills_the_type_and_severity_a_matched_issue_lacks(
    tmp_path, make_tools
):
    body = tmp_path / "b.md"
    body.write_text("B")
    matched = make_issue(3, fp=fingerprint("T", None))
    tools, calls = make_tools(Fakes(issues=[matched], view=matched))
    assert findings.main(_open_argv(body), tools) == 0
    [write] = _mutations(calls)
    assert 'issueTypeId: "IT_Gap"' in write and '"o_Low"' in write


def test_open_cli_leaves_a_matched_issue_that_holds_both_alone(tmp_path, make_tools):
    body = tmp_path / "b.md"
    body.write_text("B")
    matched = {
        **make_issue(3, fp=fingerprint("T", None)),
        "fields": {"Severity": "High"},
        "issueType": {"name": "Improvement"},
    }
    tools, calls = make_tools(Fakes(issues=[matched], view=matched))
    assert findings.main(_open_argv(body), tools) == 0
    assert _mutations(calls) == []


# --- --repo: filing into another repo's register ----------------------------------------

_OTHER = "DanielH2018/dotfiles"


def _commands(calls):
    """The `gh <noun> <verb>` pair of every recorded call, reads and writes alike."""
    return {" ".join(c[:2]) for c in calls.gh + calls.gh_json}


def test_open_cli_with_repo_aims_every_read_and_write_there(tmp_path, make_tools):
    """A dedup read against this repo while the create went elsewhere would re-file the
    finding on every run, so the reads carry the flag as well as the writes."""
    body = tmp_path / "b.md"
    body.write_text("B")
    tools, calls = make_tools(Fakes(labels=set(LABELS) - {"claude"}))
    assert findings.main([*_open_argv(body), "--repo", _OTHER], tools) == 0
    assert {"label list", "issue list", "label create", "issue create"} <= _commands(
        calls
    )
    assert aimed_at(calls, _OTHER)


def test_open_cli_with_repo_aims_the_reopen_and_release_there(
    tmp_path, issue, make_tools
):
    body = tmp_path / "b.md"
    body.write_text("B")
    fp = fingerprint("T", "a.py:1")
    closed = issue(
        3,
        state="CLOSED",
        fp=fp,
        comments=[claim_comment(_HOLDER, None, "t")],
    )
    tools, calls = make_tools(Fakes(issues=[closed]))
    argv = [*_open_argv(body), "--file", "a.py:1", "--repo", _OTHER]
    assert findings.main(argv, tools) == 0
    assert ["issue", "reopen", "3", "--repo", _OTHER] in calls.gh
    assert any(
        c[:3] == ["issue", "comment", "3"] and f"Released: `{_HOLDER}`" in c[4]
        for c in calls.gh
    )
    assert aimed_at(calls, _OTHER)


def test_open_cli_without_repo_passes_no_repo_flag(tmp_path, make_tools):
    """The rejecting half: the default files here, and no call names any repo."""
    body = tmp_path / "b.md"
    body.write_text("B")
    tools, calls = make_tools(Fakes(labels=set(LABELS) - {"kind/gap"}))
    assert findings.main(_open_argv(body), tools) == 0
    assert "issue create" in _commands(calls)
    assert not any("--repo" in c for c in calls.gh + calls.gh_json)


def test_open_cli_dry_run_with_repo_prints_the_repo(tmp_path, capsys, make_tools):
    """`run` prints the plan without reaching `tools`, so the flag has to be in the plan."""
    body = tmp_path / "b.md"
    body.write_text("B")
    tools, calls = make_tools()
    argv = [*_open_argv(body), "--repo", _OTHER, "--dry-run"]
    assert findings.main(argv, tools) == 0
    out = capsys.readouterr().out
    assert out.startswith("gh issue create") and f"--repo {_OTHER}\n" in out
    assert not calls.gh


# --- a failed create fails the command --------------------------------------------------------


def test_open_propagates_a_create_failure(tmp_path, make_tools):
    body = tmp_path / "b.md"
    body.write_text("B")
    other = subprocess.CalledProcessError(1, "gh", stderr="HTTP 422: label not found")
    tools, _ = make_tools(Fakes(gh_errors={"issue create": other}))
    assert findings.main(_open_argv(body), tools) == 1


# --- open creates the labels it is about to use -----------------------------------------------


def test_open_creates_a_missing_label_before_the_issue(tmp_path, make_tools):
    body = tmp_path / "b.md"
    body.write_text("B")
    tools, calls = make_tools(Fakes(labels=set(LABELS) - {"claude"}))
    assert findings.main(_open_argv(body), tools) == 0
    assert calls.gh[0][:3] == ["label", "create", "claude"]
    assert calls.gh[1][:2] == ["issue", "create"]


def test_open_with_every_label_present_creates_none(tmp_path, make_tools):
    body = tmp_path / "b.md"
    body.write_text("B")
    tools, calls = make_tools()
    assert findings.main(_open_argv(body), tools) == 0
    assert all(argv[:2] != ["label", "create"] for argv in calls.gh)


# --- documented exits instead of tracebacks ----------------------------------------------------


def test_open_with_a_missing_body_file_exits_64_without_calling_gh(
    tmp_path, make_tools
):
    tools, calls = make_tools()
    assert findings.main(_open_argv(tmp_path / "absent.md"), tools) == 64
    # Both boundaries: the label sync `cmd_open` runs first is a gh_json call.
    assert calls.none()


def test_a_gh_timeout_exits_1(tmp_path, capsys, make_tools):
    body = tmp_path / "b.md"
    body.write_text("B")
    slow = subprocess.TimeoutExpired("gh", 60)
    tools, calls = make_tools(Fakes(json_errors={"issue list": slow}))
    assert findings.main(_open_argv(body), tools) == 1
    assert "gh failed:" in capsys.readouterr().err
    # Which read timed out: `cmd_open` syncs labels first, and that one answered.
    assert [argv[:2] for argv in calls.gh_json] == [
        ["label", "list"],
        ["issue", "list"],
    ]


# --- a closed issue's date and state -----------------------------------------------------------


def test_open_on_a_refuted_issue_with_a_null_closed_at(
    tmp_path, capsys, issue, make_tools
):
    body = tmp_path / "b.md"
    body.write_text("B")
    existing = issue(3, state="CLOSED", labels=("refuted",), fp=fingerprint("T", None))
    existing["closedAt"] = None
    tools, calls = make_tools(Fakes(issues=[existing]))
    assert findings.main(_open_argv(body), tools) == 3
    assert "refuted" in capsys.readouterr().out
    assert not calls.gh


def test_close_help_names_every_outcome_open_will_not_reopen(capsys):
    with pytest.raises(SystemExit):
        findings.main(["close", "--help"], build_tools(Fakes())[0])
    # Only the epilog says "to reopen"; each flag's own help also names its outcome.
    _, marker, epilog = " ".join(capsys.readouterr().out.split()).partition("to reopen")
    assert marker
    assert [outcome for outcome in NO_REOPEN if outcome not in epilog] == []
