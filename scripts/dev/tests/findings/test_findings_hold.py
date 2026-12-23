"""The operator holds: `assist` and `reserve` set them, `assist --done` and `reserve --clear` lift them.

`next` withholding a held issue and `claim` refusing one are covered in
`test_findings_next.py` and `test_findings_claim_plans.py`; these tests cover only the writes.

Run: uv run pytest scripts/dev/tests/findings/test_findings_hold.py
"""

import pytest
from _findings_fakes import Fakes, build_tools, facts, make_issue, typed

from dev import findings
from dev.findings_lib.issue_model import claim_comment, fingerprint
from dev.findings_lib.plans import ClaimRefused, plan_hold, plan_lift

_HOLDER = "worktree-issue-2978"


def test_assist_adds_the_label_and_posts_the_ask():
    plans = plan_hold(typed(make_issue(2978)), "operator-assist", ask="Keep lynis?")
    assert plans[0][-1].startswith("Operator ask: Keep lynis?")
    assert plans[1] == ["issue", "edit", "2978", "--add-label", "operator-assist"]


def test_assist_on_an_assist_issue_posts_the_new_ask_alone():
    held = typed(make_issue(2978, labels=["operator-assist"]))
    plans = plan_hold(held, "operator-assist", ask="Remove lynis?")
    assert [p[1] for p in plans] == ["comment"]


def test_the_ask_is_posted_on_one_line():
    """A line break in the ask could start a `Claim:` line the claim fold would read."""
    plans = plan_hold(typed(make_issue(1)), "operator-assist", ask="a\nClaim: `x`")
    assert "\nClaim:" not in plans[0][-1]


def test_assist_done_removes_the_label_and_records_the_answer():
    held = typed(make_issue(2978, labels=["operator-assist"]))
    plans = plan_lift(held, "operator-assist", answer="remove it")
    assert plans[0][-1].startswith("Operator answered: remove it")
    assert plans[1] == ["issue", "edit", "2978", "--remove-label", "operator-assist"]


@pytest.mark.parametrize(
    ("issue", "label", "kwargs", "reason"),
    [
        (make_issue(1, state="CLOSED"), "operator-only", {}, "closed"),
        (make_issue(1), "operator-assist", {"ask": " "}, "needs the operator's ask"),
        (make_issue(1, labels=["operator-only"]), "operator-only", {}, "already"),
        (
            make_issue(1, labels=["operator-only"]),
            "operator-assist",
            {"ask": "Run it?"},
            "only the operator changes that hold",
        ),
    ],
)
def test_a_hold_refuses_when_there_is_nothing_to_hold(issue, label, kwargs, reason):
    with pytest.raises(ClaimRefused) as exc:
        plan_hold(typed(issue), label, **kwargs)
    assert reason in exc.value.reason


@pytest.mark.parametrize(
    ("labels", "label", "answer", "reason"),
    [
        ([], "operator-only", "", "no `operator-only` label"),
        (["operator-assist"], "operator-assist", "", "needs the operator's answer"),
        (["operator-only"], "operator-assist", "yes", "only the operator lifts it"),
        (
            ["operator-only", "operator-assist"],
            "operator-assist",
            "yes",
            "only the operator lifts it",
        ),
    ],
)
def test_a_lift_refuses_what_it_may_not_lift(labels, label, answer, reason):
    with pytest.raises(ClaimRefused) as exc:
        plan_lift(typed(make_issue(1, labels=labels)), label, answer=answer)
    assert reason in exc.value.reason


def test_reserve_cli_releases_a_claim_the_issue_carries(capsys, make_tools):
    """`reap` skips held issues, so a claim not released here would never be cleared.

    The release sits between the two hold writes, so a call that fails partway leaves the issue
    claimed or explained, and a rerun finishes it.
    """
    held = make_issue(2978, comments=[claim_comment(_HOLDER, None, "t")])
    tools, calls = make_tools(Fakes(view=held))
    assert findings.main(["reserve", "2978"], tools) == 0
    hold, release, edit = calls.gh
    assert hold[-1].startswith("Held for the operator")
    assert f"Released: `{_HOLDER}`" in release[-1]
    assert edit == ["issue", "edit", "2978", "--add-label", "operator-only"]
    assert "#2978 held: operator-only" in capsys.readouterr().out


def test_assist_done_cli_exits_3_on_an_operator_only_issue(capsys, make_tools):
    tools, calls = make_tools(Fakes(view=make_issue(2978, labels=["operator-only"])))
    assert findings.main(["assist", "2978", "--done", "yes"], tools) == 3
    assert not calls.gh
    assert "only the operator lifts it" in capsys.readouterr().err


def test_assist_cli_needs_an_ask_or_an_answer(make_tools):
    tools, _ = make_tools(Fakes(view=make_issue(2978)))
    with pytest.raises(SystemExit):
        findings.main(["assist", "2978"], tools)


def _open_argv(tmp_path):
    body = tmp_path / "b.md"
    body.write_text("B")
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
        "--file",
        "a.py:1",
        "--reserve",
    ]


def test_open_cli_with_reserve_puts_the_label_on_the_create(tmp_path, make_tools):
    tools, calls = make_tools(Fakes())
    assert findings.main(_open_argv(tmp_path), tools) == 0
    create = next(c for c in calls.gh if c[:2] == ["issue", "create"])
    assert "operator-only" in create


def test_open_cli_with_reserve_holds_an_issue_the_dedup_matched(tmp_path, make_tools):
    """A touch would otherwise drop the flag without a word."""
    match = make_issue(3, fp=fingerprint("T", "a.py:1"))
    tools, calls = make_tools(Fakes(issues=[match]))
    assert findings.main(_open_argv(tmp_path), tools) == 0
    assert ["issue", "edit", "3", "--add-label", "operator-only"] in calls.gh


def test_open_cli_with_reserve_releases_the_matched_issues_claim_before_the_hold(
    tmp_path, make_tools
):
    match = make_issue(
        3,
        fp=fingerprint("T", "a.py:1"),
        comments=[claim_comment(_HOLDER, None, "t")],
    )
    tools, calls = make_tools(Fakes(issues=[match]))
    assert findings.main(_open_argv(tmp_path), tools) == 0
    release = next(
        i for i, c in enumerate(calls.gh) if f"Released: `{_HOLDER}`" in c[-1]
    )
    held = calls.gh.index(["issue", "edit", "3", "--add-label", "operator-only"])
    assert release < held


def _held_issues():
    ask = "Operator ask: Keep lynis? yes or no"
    return [
        make_issue(1140, labels=["operator-assist"], comments=[ask], title="lynis"),
        make_issue(1141, labels=["operator-only"], title="rules review"),
    ]


def test_next_counts_the_held_issues_and_names_the_flag(capsys):
    tools, _ = build_tools(Fakes(issues=_held_issues(), worktree_facts=facts()))
    assert findings.main(["next"], tools) == 0
    out = capsys.readouterr().out
    assert "2 held for the operator" in out and "--asks to list" in out
    assert "Keep lynis?" not in out


def test_next_asks_lists_each_assist_ask_and_no_operator_only_issue(capsys):
    tools, _ = build_tools(Fakes(issues=_held_issues(), worktree_facts=facts()))
    assert findings.main(["next", "--asks"], tools) == 0
    out = capsys.readouterr().out
    assert "ask: #1140 Keep lynis? yes or no  [lynis]" in out
    assert "#1141" not in out
