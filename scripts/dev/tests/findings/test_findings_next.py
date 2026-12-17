"""What `next` offers, and the four reasons it withholds an issue."""

import json
from dataclasses import replace
from datetime import date

import pytest


from _findings_fakes import (
    Fakes,
    build_tools,
    facts,
    live_worktree,
    make_issue,
    operator_comment,
    typed,
)

from dev.findings import main
from lib.json_types import as_object_list
from dev.findings_lib.milestone import description_for
from dev.findings_lib.solo_only import solo_only_reasons, fanout_tooling_paths
from dev.findings_lib.issue_model import (
    claim_comment,
    waiting,
    pickable,
    pr_refs,
)

WT = "worktree-issue-1132"
TODAY = date(2026, 9, 11)


def _issue(number, labels=(), comments=(), body="", fields=None):
    return typed(
        {
            "number": number,
            "title": f"finding {number}",
            "state": "OPEN",
            "body": body,
            "labels": [{"name": n} for n in ("claude", *labels)],
            "comments": [operator_comment(b) for b in comments],
            "blockedBy": {"nodes": []},
            "createdAt": "2026-09-01T00:00:00Z",
            "url": "",
            "fields": fields,
        }
    )


def test_an_ordinary_open_issue_is_pickable():
    assert [
        r["number"]
        for r in pickable([_issue(1)], live_claims=set(), pr_refs=set(), today=TODAY)
    ] == [1]


@pytest.mark.parametrize("hold", ["operator-assist", "operator-only"])
def test_a_held_issue_is_not_pickable(hold):
    assert (
        pickable(
            [_issue(1, labels=[hold])],
            live_claims=set(),
            pr_refs=set(),
            today=TODAY,
        )
        == []
    )


def test_an_issue_deferred_to_tomorrow_is_not_pickable():
    issue = _issue(1, fields={"Not Before": "2026-09-12"})
    assert pickable([issue], live_claims=set(), pr_refs=set(), today=TODAY) == []
    assert [r["number"] for r in waiting([issue], today=TODAY)] == [1]


def test_an_issue_deferred_to_today_is_pickable():
    """`not-before: D` means workable ON D — the boundary a later reader gets wrong."""
    issue = _issue(1, fields={"Not Before": "2026-09-11"})
    rows = pickable([issue], live_claims=set(), pr_refs=set(), today=TODAY)
    assert [r["number"] for r in rows] == [1]
    assert waiting([issue], today=TODAY) == []


def test_an_issue_deferred_to_yesterday_is_pickable():
    issue = _issue(1, fields={"Not Before": "2026-09-10"})
    rows = pickable([issue], live_claims=set(), pr_refs=set(), today=TODAY)
    assert [r["number"] for r in rows] == [1]


def test_a_not_before_value_that_does_not_parse_is_no_deferral():
    """`issue_rows` feeds the docs cron, so a malformed value must not raise."""
    issue = _issue(1, fields={"Not Before": "whenever"})
    assert issue.not_before is None
    rows = pickable([issue], live_claims=set(), pr_refs=set(), today=TODAY)
    assert [r["number"] for r in rows] == [1]


def test_a_held_issue_is_not_listed_as_deferred_either():
    issue = _issue(1, labels=["operator-only"], fields={"Not Before": "2026-09-20"})
    assert waiting([issue], today=TODAY) == []


def test_a_live_claimed_issue_is_not_pickable():
    issue = _issue(1, comments=[claim_comment(WT, None, "t")])
    assert pickable([issue], live_claims={1}, pr_refs=set(), today=TODAY) == []


def test_a_stale_claimed_issue_is_pickable():
    issue = _issue(1, comments=[claim_comment(WT, None, "t")])
    assert [
        r["number"]
        for r in pickable([issue], live_claims=set(), pr_refs=set(), today=TODAY)
    ] == [1]


def test_an_issue_with_an_open_pr_is_not_pickable():
    assert pickable([_issue(1)], live_claims=set(), pr_refs={1}, today=TODAY) == []


def test_fanout_tooling_paths_finds_bare_and_pathed_citations_only():
    body = (
        "`fanout_place.py status`, `fanout_lib/brief.py` and "
        "scripts/dev/fanout_lib/review/review.py:120, "
        "the `.claude/hooks/fanout-stop.py` hook; not scripts/dev/tests/"
        "test_fanout_review.py, the issue-fanout skill or ~/.claude/fanout/."
    )
    assert fanout_tooling_paths(body) == [
        ".claude/hooks/fanout-stop.py",
        "fanout_lib/brief.py",
        "fanout_place.py",
        "scripts/dev/fanout_lib/review/review.py",
    ]


def test_fanout_vocabulary_in_a_title_or_body_that_names_no_path_is_flagged():
    title = "The fan-out review holds a correct fix on a finding the fix resolved"
    assert solo_only_reasons(title, "The hold names no file.") == ["fan out review"]
    assert solo_only_reasons("t", "Two Fanout Reviews ended the batch.") == [
        "fanout reviews"
    ]


def test_fanout_vocabulary_absent_review_wording_is_clean():
    title = "Review the red gate helper and the green gate image tag"
    body = "A code review found the fan-out tests and a red lock file; nothing about the pipeline."
    assert solo_only_reasons(title, body) == []
    assert solo_only_reasons("fan-out review", "t", "DanielH2018/dotfiles") == []


def test_pickable_orders_high_severity_first():
    low = _issue(1, fields={"Severity": "Low"})
    high = _issue(2, fields={"Severity": "High"})
    rows = pickable([low, high], live_claims=set(), pr_refs=set(), today=TODAY)
    assert [r["number"] for r in rows] == [2, 1]


def test_a_review_leftover_ranks_after_every_fresh_issue_whatever_its_severity():
    leftover = _issue(1, labels=["review-leftover"], fields={"Severity": "High"})
    fresh_low = _issue(2, fields={"Severity": "Low"})
    fresh_high = _issue(3, fields={"Severity": "High"})
    rows = pickable(
        [leftover, fresh_low, fresh_high], live_claims=set(), pr_refs=set(), today=TODAY
    )
    assert [r["number"] for r in rows] == [3, 2, 1]


def test_pr_refs_ignores_a_bare_issue_mention():
    assert pr_refs(["see #4", "closes issue 5"]) == set()


# --- main(["next", ...]): the handler's own plumbing, not just pickable() -----------------


def test_next_via_main_lists_an_ordinary_open_issue(capsys):
    """Exercises the plumbing `pickable()` alone can't: parser wiring, dispatch, JSON."""
    issue = make_issue(1132)
    tools, _ = build_tools(Fakes(issues=[issue], worktree_facts=facts()))
    assert main(["next", "--json"], tools) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["number"] for r in rows] == [1132]


def test_next_json_prints_the_tracked_file_a_bare_filename_names(capsys):
    ci_yml = ".github/workflows/ci.yml"
    issue = {**make_issue(9224), "body": "`ci.yml` fetches the tool inline"}
    fakes = Fakes(issues=[issue], worktree_facts=facts(), tracked=frozenset({ci_yml}))
    tools, _ = build_tools(fakes)
    assert main(["next", "--json"], tools) == 0
    (row,) = json.loads(capsys.readouterr().out)
    assert row["paths"] == [ci_yml]


def test_next_text_render_marks_a_stale_claim_and_names_reap(capsys):
    """`next`'s whole text render was uncovered — every other test passes `--json`.

    One test for the three things it prints: the row, the marker naming who holds a stale
    claim, and the note pointing at `reap`. `next` offering a stale-claimed issue is the
    behaviour `pickable` pins; this pins that the operator is TOLD, which is the half that
    turned a correct offer into an unexplained exit 3 from `claim`.
    """
    stale_wt = "worktree-gone"
    free = make_issue(1140, title="nobody holds this")
    held = make_issue(
        1132, title="stale claim on this", comments=[claim_comment(stale_wt, None, "t")]
    )
    tools, _ = build_tools(Fakes(issues=[free, held], worktree_facts=facts()))
    assert main(["next"], tools) == 0
    out = capsys.readouterr().out
    assert "#1140" in out and "#1132" in out
    assert f"[stale claim by `{stale_wt}`]" in out
    assert "reap" in out


def test_next_json_names_the_stale_claim_holder_and_null_for_a_free_issue(capsys):
    # The JSON consumer gets what the text render's `[stale claim by ...]` marker says.
    free = make_issue(1140)
    held = make_issue(1132, comments=[claim_comment("worktree-gone", None, "t")])
    tools, _ = build_tools(Fakes(issues=[free, held], worktree_facts=facts()))
    assert main(["next", "--json"], tools) == 0
    rows = json.loads(capsys.readouterr().out)
    assert {r["number"]: r["stale_claim_by"] for r in rows} == {
        1140: None,
        1132: "worktree-gone",
    }


def test_next_json_offers_a_fanout_tooling_issue_marked_solo_only(capsys):
    tooling = make_issue(1150)
    tooling["body"] = "Fix `fanout_place.py stop`."
    tools, _ = build_tools(
        Fakes(issues=[tooling, make_issue(1151)], worktree_facts=facts())
    )
    assert main(["next", "--json"], tools) == 0
    rows = json.loads(capsys.readouterr().out)
    assert {r["number"]: r["solo_only"] for r in rows} == {1150: True, 1151: False}


def _behind_a_stale_index(fakes: Fakes, missing: int):
    """Tools whose search-backed `issue list` omits issue ``missing``, as a stale index does."""
    tools, _ = build_tools(fakes)
    database = tools.gh_json

    def gh_json(*argv, **kwargs):
        answer = database(*argv, **kwargs)
        if argv[:2] == ("issue", "list") and {"--label", "--search"} & set(argv):
            rows = as_object_list(answer, "issue list")
            return [i for i in rows if i["number"] != missing]
        return answer

    return replace(tools, gh_json=gh_json)


def test_next_lists_an_issue_the_search_index_misses_and_claim_accepts(capsys):
    issue = make_issue(10820)
    tools = _behind_a_stale_index(
        Fakes(issues=[issue], view=issue, worktree_facts=live_worktree(WT)), 10820
    )
    assert main(["next", "--json"], tools) == 0
    assert [r["number"] for r in json.loads(capsys.readouterr().out)] == [10820]
    assert main(["--dry-run", "claim", "10820", "--worktree", WT], tools) == 0
    assert "#10820 would be claimed" in capsys.readouterr().out


def test_an_issue_an_open_pr_closes_is_neither_listed_nor_claimable(capsys):
    issue = make_issue(10820)
    tools, calls = build_tools(
        Fakes(
            issues=[issue],
            view=issue,
            prs=[{"body": "Closes #10820"}],
            worktree_facts=live_worktree(WT),
        )
    )
    assert main(["next", "--json"], tools) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert main(["claim", "10820", "--worktree", WT], tools) == 3
    assert "an open PR closes it" in capsys.readouterr().err
    assert calls.gh == []


def test_a_claim_continuing_the_closing_prs_branch_is_clean(capsys):
    """A fan-out relaunch claims an issue its own batch's open PR closes, and continues it."""
    issue = make_issue(10820)
    tools, calls = build_tools(
        Fakes(
            issues=[issue],
            view=issue,
            prs=[{"body": "Closes #10820", "headRefName": "worktree-fanout-10820"}],
            worktree_facts=live_worktree(WT),
        )
    )
    argv = ["claim", "10820", "--worktree", WT, "--continues", "worktree-fanout-10820"]
    assert main(argv, tools) == 0
    assert "#10820 claimed" in capsys.readouterr().out
    assert any(c[:2] == ["issue", "comment"] for c in calls.gh)


def test_a_claim_continuing_another_branch_is_flagged(capsys):
    """`--continues` lifts the refusal for its own branch's PR alone."""
    # fact: .claude/skills/issue-fanout/SKILL.md#3. Spawn
    issue = make_issue(10820)
    tools, calls = build_tools(
        Fakes(
            issues=[issue],
            view=issue,
            prs=[
                {"body": "Closes #10820", "headRefName": "worktree-fanout-10820"},
                {"body": "Fixes #10820", "headRefName": "claude/someone-else"},
            ],
            worktree_facts=live_worktree(WT),
        )
    )
    argv = ["claim", "10820", "--worktree", WT, "--continues", "worktree-fanout-10820"]
    assert main(argv, tools) == 3
    assert "an open PR closes it" in capsys.readouterr().err
    assert calls.gh == []


def test_next_leaves_out_an_open_issue_without_the_claude_label(capsys):
    outside = {**make_issue(7), "labels": [{"name": "dependencies"}]}
    tools, _ = build_tools(
        Fakes(issues=[outside, make_issue(8)], worktree_facts=facts())
    )
    assert main(["next", "--json"], tools) == 0
    assert [r["number"] for r in json.loads(capsys.readouterr().out)] == [8]


def test_next_json_marks_an_issue_whose_title_names_the_fanout_review_solo_only(
    capsys,
):
    prose = make_issue(5400, title="The fan-out review strands a correct fix")
    tools, _ = build_tools(
        Fakes(issues=[prose, make_issue(1151)], worktree_facts=facts())
    )
    assert main(["next", "--json"], tools) == 0
    rows = json.loads(capsys.readouterr().out)
    assert {r["number"]: r["solo_only"] for r in rows} == {5400: True, 1151: False}


def test_next_json_does_not_mark_another_repos_issue_solo_only(capsys):
    """A dotfiles batch cannot edit this repo's pipeline, so the gate's reason is absent."""
    tooling = make_issue(829)
    tooling["body"] = "The hint must name `scripts/dev/fanout.py place launch`."
    tools, _ = build_tools(Fakes(issues=[tooling], worktree_facts=facts()))
    assert main(["next", "--json", "--repo", "DanielH2018/dotfiles"], tools) == 0
    rows = json.loads(capsys.readouterr().out)
    assert {r["number"]: r["solo_only"] for r in rows} == {829: False}


def test_next_json_resolves_no_bare_filename_of_another_repos_issue(capsys):
    hook = {**make_issue(829), "body": "`session-health.py` prints the banner twice"}
    here = frozenset({".claude/hooks/session-health.py"})
    tools, _ = build_tools(Fakes(issues=[hook], worktree_facts=facts(), tracked=here))
    assert main(["next", "--json", "--repo", "DanielH2018/dotfiles"], tools) == 0
    (row,) = json.loads(capsys.readouterr().out)
    assert row["paths"] == []


def test_next_text_render_marks_a_solo_only_issue(capsys):
    tooling = make_issue(1150, title="tooling")
    tooling["body"] = "scripts/dev/fanout_lib/review/fix_round.py drops the commit"
    tools, _ = build_tools(
        Fakes(issues=[tooling, make_issue(1151)], worktree_facts=facts())
    )
    assert main(["next"], tools) == 0
    lines = capsys.readouterr().out.splitlines()
    assert any("#1150" in ln and "[solo-only" in ln for ln in lines)
    assert not any("#1151" in ln and "[solo-only" in ln for ln in lines)


def test_next_text_render_marks_nothing_when_no_claim_is_stale(capsys):
    """The rejecting half: no marker and no `reap` note when every offered issue is free."""
    tools, _ = build_tools(Fakes(issues=[make_issue(1140)], worktree_facts=facts()))
    assert main(["next"], tools) == 0
    out = capsys.readouterr().out
    assert "#1140" in out
    assert "stale claim" not in out
    assert "reap" not in out


def test_next_says_so_when_nothing_is_pickable(capsys):
    tools, _ = build_tools(
        Fakes(
            issues=[make_issue(1140, labels=["operator-only"])], worktree_facts=facts()
        )
    )
    assert main(["next"], tools) == 0
    assert "nothing to pick up" in capsys.readouterr().out


def _held_issues():
    ask = "Operator ask: Keep lynis? yes or no"
    return [
        make_issue(1140, labels=["operator-assist"], comments=[ask], title="lynis"),
        make_issue(1141, labels=["operator-only"], title="rules review"),
    ]


def test_next_counts_the_held_issues_and_names_the_flag(capsys):
    tools, _ = build_tools(Fakes(issues=_held_issues(), worktree_facts=facts()))
    assert main(["next"], tools) == 0
    out = capsys.readouterr().out
    assert "2 held for the operator" in out and "--asks to list" in out
    assert "Keep lynis?" not in out


def test_next_asks_lists_each_assist_ask_and_no_operator_only_issue(capsys):
    tools, _ = build_tools(Fakes(issues=_held_issues(), worktree_facts=facts()))
    assert main(["next", "--asks"], tools) == 0
    out = capsys.readouterr().out
    assert "ask: #1140 Keep lynis? yes or no  [lynis]" in out
    assert "#1141" not in out


def test_next_withholds_a_live_claim_when_the_git_read_fails(capsys):
    """The safety-critical branch: a git-read failure must not read as "no claims are live".

    Pins the withhold end to end through `main`, not just through `pickable`.
    """
    held = make_issue(1132, comments=[claim_comment(WT, None, "t")])
    tools, _ = build_tools(Fakes(issues=[held], worktree_facts=facts(ok=False)))
    assert main(["next", "--json"], tools) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows == []


def test_next_withholds_an_issue_an_open_pr_already_closes(capsys):
    """The open-PR filter was proven only through `pickable` with a hand-fed set.

    No test drove `main(["next"])` with `Fakes(prs=[...])`, so `open_pr_refs` could return an
    empty set and the whole suite stayed green.
    """
    spoken_for = make_issue(1132, title="a PR already says it closes this")
    free = make_issue(1140, title="nobody has this")
    tools, _ = build_tools(
        Fakes(
            issues=[spoken_for, free],
            prs=[{"body": "Closes #1132"}],
            worktree_facts=facts(),
        )
    )
    assert main(["next", "--json"], tools) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["number"] for r in rows] == [1140]


def test_next_offers_an_issue_no_open_pr_mentions(capsys):
    """The rejecting half of the pair above: an empty PR list withholds nothing."""
    tools, _ = build_tools(
        Fakes(issues=[make_issue(1132)], prs=[], worktree_facts=facts())
    )
    assert main(["next", "--json"], tools) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["number"] for r in rows] == [1132]


def test_next_limit_bounds_the_list(capsys):
    """`--limit` had no test at all, so the slice could be deleted outright."""
    tools, _ = build_tools(
        Fakes(issues=[make_issue(1132), make_issue(1140)], worktree_facts=facts())
    )
    assert main(["next", "--limit", "1", "--json"], tools) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1


def test_next_with_no_limit_returns_every_pickable_issue(capsys):
    """The accepting half, and the operator-requested change it guards.

    A default `--limit` of 10 truncates silently. An orchestrator read `next --json`, got 10
    rows and took them for the whole free set while 12 more sat invisible. A view blind to
    real state that does not announce it is a silent failure, so the default is unbounded
    and `--limit N` is the opt-in bound. Eleven issues, so a reintroduced default of 10
    fails here rather than passing by coincidence.
    """
    issues = [make_issue(1100 + n) for n in range(11)]
    tools, _ = build_tools(Fakes(issues=issues, worktree_facts=facts()))
    assert main(["next", "--json"], tools) == 0
    assert len(json.loads(capsys.readouterr().out)) == 11


MILESTONES = "repos/DanielH2018/server/milestones"
BACKUPS = {"title": "Backups", "number": 9, "state": "open"}
SHIPPED = {"title": "Shipped", "number": 4, "state": "closed"}


def _next_in(milestone, capsys):
    """The numbers `next --milestone <milestone> --json` lists from a four-issue register."""
    claim = claim_comment(WT, None, "2026-09-10T00:00:00Z")
    issues = [
        {**make_issue(1), "milestone": BACKUPS},
        {**make_issue(2, comments=[claim]), "milestone": BACKUPS},
        {**make_issue(3), "milestone": None},
        {**make_issue(4), "milestone": SHIPPED},
    ]
    tools, _ = build_tools(
        Fakes(
            issues=issues,
            worktree_facts=live_worktree(WT),
            api={MILESTONES: [[BACKUPS, SHIPPED]]},
        )
    )
    code = main(["next", "--json", "--milestone", milestone], tools)
    return code, capsys.readouterr()


@pytest.mark.parametrize(
    ("milestone", "offered"),
    [("Backups", [1]), ("Shipped", [4]), ("none", [3, 4])],
    ids=["its-free-issues-only", "a-closed-milestone", "none-is-no-open-milestone"],
)
def test_next_milestone_lists_what_that_milestone_holds(milestone, offered, capsys):
    code, captured = _next_in(milestone, capsys)
    assert code == 0
    assert sorted(r["number"] for r in json.loads(captured.out)) == offered


def test_next_milestone_refuses_a_title_no_milestone_has(capsys):
    with pytest.raises(SystemExit) as refused:
        _next_in("Backup", capsys)
    assert refused.value.code == 64
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no milestone is titled `Backup`" in captured.err


LEAD = "worktree-backup-lead"
PROJECT = {**BACKUPS, "description": description_for(LEAD, project=True)}


def _next_beside(held_in, capsys, *argv):
    """`next` over issue 1, which the milestone ``held_in`` holds, and the loose issue 3."""
    issues = [{**make_issue(1), "milestone": held_in}, make_issue(3)]
    tools, _ = build_tools(
        Fakes(issues=issues, worktree_facts=facts(), api={MILESTONES: [[held_in]]})
    )
    assert main(["next", *argv], tools) == 0
    return capsys.readouterr()


def test_next_withholds_and_counts_an_issue_an_open_project_reserves(capsys):
    out = _next_beside(PROJECT, capsys).out.splitlines()
    assert out[0] == (
        '1 reserved by a project (1 in `Backups`); --milestone "<title>" to list'
    )
    assert [line.split()[0] for line in out[1:]] == ["#3"]


def test_next_milestone_lists_the_backlog_of_the_project_it_names(capsys):
    captured = _next_beside(PROJECT, capsys, "--json", "--milestone", "Backups")
    assert [r["number"] for r in json.loads(captured.out)] == [1]
    assert captured.err == ""
