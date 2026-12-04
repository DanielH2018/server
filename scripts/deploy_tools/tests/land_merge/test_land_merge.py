"""--arm-merge and --await-merge, driven directly against a fake gh.

The failure the await half guards is a landing that SITS: a PR never merges from
CONFLICTING or from a red PR CI, and GitHub reports neither in `state`, so the loop burned
the 2700s budget and printed merge-timeout. The accept halves matter as much: GitHub
serves `mergeable: UNKNOWN` until it computes mergeability, and await_ci answers `pending`
until a required check registers.

WHICH ASSERTIONS ARE ON TEXT, AND WHY. A printed line is asserted here only where it is the
ONLY thing that distinguishes two behaviours that make the identical `gh` calls. Everywhere the `calls` list already
settles what happened, the wording is not asserted: a text assertion standing in for a
behaviour the fakes already record breaks on a rewording and proves nothing extra.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_merge.py
"""

import re
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from _land_fakes import Fakes
from deploy_tools.land_lib import closing_refs, merge, stall
from deploy_tools.land_lib.outcome import Outcome
from deploy_tools.land_lib.pr_json import CommitMessage

_OPEN = {"state": "OPEN", "title": "Bump vale to 3.19.0", "body": "Closes #12\n"}


def _wait(states: list[str]):
    return [
        {"state": s, "mergeable": m, "headRefOid": h}
        for s, m, h in (x.split() for x in states)
    ]


def test_arm_merge_leaves_the_pr_title_for_the_direct_merge(landing):
    ln, calls = landing(
        Fakes(gh_views={"state,title,body,reviewDecision": _OPEN}),
        arm_merge=True,
        await_merge=True,
    )
    merge.arm_merge(ln)
    assert ln.direct_merge_subject == "Bump vale to 3.19.0"
    assert not [c for c in calls if c[0] == "gh"]


def test_arm_merge_subject_overrides_the_pr_title(landing):
    ln, _ = landing(
        Fakes(gh_views={"state,title,body,reviewDecision": _OPEN}),
        subject="Pin vale",
        await_merge=True,
    )
    merge.arm_merge(ln)
    assert ln.direct_merge_subject == "Pin vale"


def test_arm_merge_is_a_no_op_on_a_merged_pr(landing):
    ln, calls = landing(
        Fakes(
            gh_views={"state,title,body,reviewDecision": {**_OPEN, "state": "MERGED"}}
        )
    )
    merge.arm_merge(ln)
    assert not [c for c in calls if c[0] == "gh"]


def test_arm_merge_dies_on_a_closed_pr(landing):
    ln, _ = landing(
        Fakes(
            gh_views={"state,title,body,reviewDecision": {**_OPEN, "state": "CLOSED"}}
        )
    )
    with pytest.raises(Outcome) as exc:
        merge.arm_merge(ln)
    assert exc.value.rc == 1 and "closed without merging" in exc.value.error
    assert ln.ledger.cause == "pr-closed"


def _by(login: str) -> dict:
    return {"author": {"is_bot": login.startswith("app/"), "login": login}}


def test_arm_merge_refuses_another_author_when_one_is_required(landing):
    """The renovate agent's contract, enforced: a human's PR is never armed by its session."""
    ln, calls = landing(
        Fakes(
            gh_views={
                "state,title,body,reviewDecision": _OPEN,
                "author": _by("DanielH2018"),
            }
        ),
        arm_merge=True,
        require_author="app/renovate",
    )
    with pytest.raises(Outcome) as exc:
        merge.arm_merge(ln)
    assert exc.value.rc == 1 and "DanielH2018, not app/renovate" in exc.value.error
    assert not [c for c in calls if c[0] == "gh"]


def test_arm_merge_accepts_the_required_authors_pr(landing):
    ln, _ = landing(
        Fakes(
            gh_views={
                "state,title,body,reviewDecision": _OPEN,
                "author": _by("app/renovate"),
            }
        ),
        arm_merge=True,
        await_merge=True,
        require_author="app/renovate",
    )
    merge.arm_merge(ln)
    assert ln.direct_merge_subject


@pytest.mark.parametrize(
    "body",
    [
        "Filed and not fixed: #2509",  # PR #2510's own wording, which closed #2509
        "This also resolves #17 eventually.",
        "Half of it fixes #17.",
    ],
)
def test_a_closing_keyword_inside_a_sentence_is_stray(body):
    assert closing_refs.stray_closing_refs(body) == [body]


@pytest.mark.parametrize(
    "body",
    [
        "Closes #2513",
        "- Closes #2513\n- Closes #2514",
        "**Fixes #12**",
        "Filed for later: #2509",
        "See #2509 for the follow-up.",
        "Closes #2428, closes #2429.",
        "Three test-tree issues from one fan-out batch. Closes #2379. Closes #2404.",
        "**`Closes #2413` — the SSH directory task hardened root's `.ssh`.**",
    ],
)
def test_a_deliberate_close_and_a_bare_reference_are_clean(body):
    assert closing_refs.stray_closing_refs(body) == []


def test_arm_merge_refuses_a_body_that_would_close_an_unfixed_issue(landing):
    """A body saying "not fixed: #N" closes #N on merge, so the arm refuses before merging."""
    ln, calls = landing(
        Fakes(
            gh_views={
                "state,title,body,reviewDecision": {
                    **_OPEN,
                    "body": "Filed and not fixed: #2509\n",
                }
            }
        ),
        arm_merge=True,
    )
    with pytest.raises(Outcome) as exc:
        merge.arm_merge(ln)
    assert exc.value.rc == 1 and "Filed and not fixed: #2509" in exc.value.error
    # The refusal must happen BEFORE the merge call: reopening the issue is a hand step.
    assert not [c for c in calls if c[0] == "gh"]


def _commit(body: str) -> CommitMessage:
    return {"messageHeadline": "Add a throwaway role", "messageBody": body}


# A mid-sentence keyword, wrapped so it starts a line.
_WRAPPED_STRAY = (
    "The role is a throwaway, and the PR that\ncloses #10112 removes the role.\n"
)


@pytest.mark.parametrize(
    "body",
    [
        "Why: the PR that\ncloses #10112 removes the role.",
        "Note: this change\ncloses #5 as a side effect.",
    ],
)
def test_a_wrapped_keyword_under_a_label_line_is_stray(body):
    assert len(closing_refs.stray_commit_refs([_commit(body)])) == 1


def test_a_wrapped_mid_sentence_keyword_in_a_commit_is_stray():
    assert closing_refs.stray_commit_refs([_commit(_WRAPPED_STRAY)]) == [
        "Add a throwaway role: The role is a throwaway, and the PR that "
        "closes #10112 removes the role."
    ]


@pytest.mark.parametrize(
    "body",
    [
        "Closes #10112",
        "The role is a throwaway.\nCloses #10112.",
        "- Closes #1\n- Closes #2",
        "Filed for later: #10112",
        "Bump vale\n- Closes #5",
        "Co-Authored-By: A <a@b.c>\nFixes #5",
        "Refs: #3\nCloses #5",
    ],
)
def test_a_deliberate_close_in_a_commit_is_clean(body):
    assert closing_refs.stray_commit_refs([_commit(body)]) == []


def test_arm_merge_refuses_a_clean_body_whose_commit_would_close_an_issue(landing):
    """GitHub builds the squash body from the commits, so their keywords close issues too."""
    ln, calls = landing(
        Fakes(
            gh_views={
                "state,title,body,reviewDecision": {**_OPEN, "body": "See #10112.\n"},
                "commits": {"commits": [_commit(_WRAPPED_STRAY)]},
            }
        ),
        arm_merge=True,
    )
    with pytest.raises(Outcome) as exc:
        merge.arm_merge(ln)
    assert exc.value.rc == 1
    assert "commit Add a throwaway role: " in exc.value.error
    assert "the PR that closes #10112 removes the role." in exc.value.error
    assert not [c for c in calls if c[0] == "gh"]


@pytest.mark.parametrize("review", ["", "REVIEW_REQUIRED"])
def test_arm_merge_refuses_while_the_repo_is_private(landing, review):
    """No ruleset is enforced on a private free-plan repo, so the direct merge arm_merge
    leaves for await_merge may not go ahead."""
    ln, calls = landing(
        Fakes(
            gh_views={
                "state,title,body,reviewDecision": {**_OPEN, "reviewDecision": review}
            },
            repo={"visibility": "private"},
        ),
        arm_merge=True,
        await_merge=True,
    )
    with pytest.raises(Outcome) as exc:
        merge.arm_merge(ln)
    assert exc.value.rc == 1 and "repo is private" in exc.value.error
    assert not [c for c in calls if c[0] == "gh"]
    assert not ln.direct_merge_subject


def test_arm_merge_accepts_a_public_repo_after_reading_its_visibility(landing):
    ln, calls = landing(
        Fakes(gh_views={"state,title,body,reviewDecision": _OPEN}),
        arm_merge=True,
        await_merge=True,
    )
    merge.arm_merge(ln)
    assert "gh:repo" in [c[0] for c in calls]
    assert ln.direct_merge_subject


def test_arm_merge_names_the_field_when_the_visibility_read_is_the_wrong_shape(landing):
    ln, _ = landing(
        Fakes(gh_views={"state,title,body,reviewDecision": _OPEN}),
        arm_merge=True,
        await_merge=True,
    )
    read = ln.tools.gh_json
    ln.tools.gh_json = lambda *a, **k: (
        ["public"] if a[:2] == ("api", "repos/{owner}/{repo}") else read(*a, **k)
    )
    with pytest.raises(Outcome) as exc:
        merge.arm_merge(ln)
    assert exc.value.rc == 1
    assert "gh api repos: expected a JSON object, got list" in exc.value.error


def test_arm_merge_reads_no_author_when_none_is_required(landing):
    """An interactive landing makes exactly the calls it made before the check existed."""
    ln, calls = landing(
        Fakes(gh_views={"state,title,body,reviewDecision": _OPEN}),
        arm_merge=True,
        await_merge=True,
    )
    merge.arm_merge(ln)
    assert not [c for c in calls if c[0] == "gh:author"], calls


def test_arm_merge_on_a_merged_pr_stays_a_no_op_under_a_required_author(landing):
    ln, calls = landing(
        Fakes(
            gh_views={"state,title,body,reviewDecision": {**_OPEN, "state": "MERGED"}}
        ),
        require_author="app/renovate",
    )
    merge.arm_merge(ln)
    assert not [c for c in calls if c[0] == "gh"]


@pytest.mark.parametrize(
    "states, verdict",
    [
        (["OPEN CONFLICTING dead", "OPEN CONFLICTING dead"], "merge-conflict"),
        (
            ["OPEN CONFLICTING dead", "OPEN MERGEABLE dead", "CLOSED MERGEABLE dead"],
            "refused",
        ),
        (["OPEN UNKNOWN dead", "OPEN UNKNOWN dead", "CLOSED UNKNOWN dead"], "refused"),
    ],
)
def test_only_a_settled_conflict_ends_the_wait(landing, states, verdict):
    ln, _ = landing(Fakes(gh_views={"state,mergeable,headRefOid": _wait(states)}))
    with pytest.raises(Outcome) as exc:
        merge.await_merge(ln)
    assert exc.value.rc == 1
    assert exc.value.verdict == verdict
    if verdict == "refused":
        assert "closed without merging" in exc.value.error
        assert ln.ledger.cause == "pr-closed"
    else:
        assert ln.ledger.cause == ""


def test_a_red_pr_ci_ends_the_wait(landing):
    ln, _ = landing(
        Fakes(
            gh_views={"state,mergeable,headRefOid": _wait(["OPEN MERGEABLE dead"])},
            await_ci=[(1, "dead1234: CI RED")],
        )
    )
    with pytest.raises(Outcome) as exc:
        merge.await_merge(ln)
    assert exc.value.verdict == "pr-ci-red" and "dead1234: CI RED" in exc.value.error


def _refused_merge(landing, refusal: str, **checks):
    """A green head whose direct merges GitHub refuses with `refusal`; `checks` fakes its reads.

    Returns the Outcome that ends the wait, and the name of each call the fakes recorded.
    """
    ln, calls = landing(
        Fakes(
            gh_views={
                "state,mergeable,headRefOid": _wait(
                    ["OPEN MERGEABLE dead", "CLOSED MERGEABLE dead"]
                )
            },
            await_ci=[(0, "CI green")],
            **checks,
        )
    )
    ln.direct_merge_subject = "Remove dead music torrents"
    stderr = f"gh: Repository rule violations found\n\n{refusal}\n\n (HTTP 405)"
    fake_gh = ln.tools.gh

    def gh(*args, **kwargs):
        if args[:3] == ("api", "-X", "PUT") and args[3].endswith("/merge"):
            raise subprocess.CalledProcessError(1, args, stderr=stderr)
        return fake_gh(*args, **kwargs)

    ln.tools = replace(ln.tools, gh=gh)
    with pytest.raises(Outcome) as exc:
        merge.await_merge(ln)
    return exc.value, [c[0] for c in calls]


def test_a_failing_required_check_ends_the_wait(landing):
    out, _ = _refused_merge(
        landing, 'Required status check "renovate config validator" is failing.'
    )
    assert out.verdict == "pr-ci-red" and "renovate config validator" in out.error


def test_a_required_check_in_progress_keeps_the_wait_going(landing):
    out, _ = _refused_merge(
        landing, 'Required status check "renovate config validator" is in progress.'
    )
    assert out.verdict == "refused" and "closed without merging" in out.error


def _run(name: str, status: str, conclusion: str | None) -> dict:
    return {"name": name, "status": status, "conclusion": conclusion}


_REQUIRED = ["prek (lint + validate + tests + secrets)", "renovate config validator"]


def test_an_aggregate_refusal_with_a_failed_required_check_ends_the_wait(landing):
    out, _ = _refused_merge(
        landing,
        "2 of 2 required status checks are in progress.",
        required_contexts=_REQUIRED,
        check_runs=[
            _run(_REQUIRED[0], "completed", "success"),
            _run(_REQUIRED[1], "completed", "failure"),
        ],
    )
    assert out.verdict == "pr-ci-red" and "renovate config validator" in out.error


def test_an_aggregate_refusal_with_only_an_optional_check_failed_keeps_the_wait_going(
    landing,
):
    out, reads = _refused_merge(
        landing,
        "2 of 2 required status checks are in progress.",
        required_contexts=_REQUIRED,
        check_runs=[
            _run(_REQUIRED[0], "in_progress", None),
            _run(_REQUIRED[1], "completed", "cancelled"),
            _run("docs preview", "completed", "failure"),
        ],
    )
    assert out.verdict == "refused" and "closed without merging" in out.error
    assert "gh:check-runs" in reads


def test_an_aggregate_refusal_whose_ruleset_read_fails_keeps_the_wait_going(landing):
    out, reads = _refused_merge(
        landing,
        "1 of 2 required status checks are failing.",
        required_contexts=subprocess.CalledProcessError(
            1, "gh", stderr="HTTP 404: Not Found"
        ),
        check_runs=[_run(_REQUIRED[1], "completed", "failure")],
    )
    assert out.verdict == "refused" and "closed without merging" in out.error
    assert "gh:rules/branches" in reads and "gh:check-runs" not in reads


@pytest.mark.parametrize("ci_rc", [75, 2])
def test_a_ci_answer_that_is_not_red_keeps_the_wait_going(landing, ci_rc):
    """75 is `pending`, the grace period; 2 is the disarmed gate, which checked nothing."""
    ln, _ = landing(
        Fakes(
            gh_views={
                "state,mergeable,headRefOid": _wait(
                    ["OPEN MERGEABLE dead", "CLOSED MERGEABLE dead"]
                )
            },
            await_ci=[(ci_rc, "pending")],
        )
    )
    with pytest.raises(Outcome) as exc:
        merge.await_merge(ln)
    assert (
        exc.value.verdict == "refused" and "closed without merging" in exc.value.error
    )


def test_the_merge_budget_ends_the_wait_with_its_own_verdict(landing):
    """Unreachable in the bash harness: LAND_MERGE_POLL=0 never advanced `waited`."""
    ln, _ = landing(
        Fakes(
            gh_views={"state,mergeable,headRefOid": _wait(["OPEN MERGEABLE dead"])},
            await_ci=[(75, "pending")],
        ),
        merge_timeout=1,
        merge_poll=1,
    )
    with pytest.raises(Outcome) as exc:
        merge.await_merge(ln)
    assert (exc.value.rc, exc.value.verdict) == (75, "merge-timeout")


@pytest.mark.parametrize("ci_rc, names_the_rerun", [(75, True), (2, False)])
def test_the_merge_budget_names_a_head_ci_never_decided(
    landing, ci_rc, names_the_rerun
):
    """A cancelled or draft-skipped run on the head waits out the budget. The message
    is the only difference from a disarmed gate's timeout, so it is asserted."""
    ln, _ = landing(
        Fakes(
            gh_views={"state,mergeable,headRefOid": _wait(["OPEN MERGEABLE dead"])},
            await_ci=[(ci_rc, "dead1234: no verdict after 0s")],
        ),
        merge_timeout=1,
        merge_poll=1,
    )
    with pytest.raises(Outcome) as exc:
        merge.await_merge(ln)
    assert exc.value.verdict == "merge-timeout"
    assert ("gh run rerun" in exc.value.error) is names_the_rerun


def test_a_merged_pr_leaves_the_wait(landing, capsys):
    ln, _ = landing(
        Fakes(gh_views={"state,mergeable,headRefOid": _wait(["MERGED MERGEABLE dead"])})
    )
    merge.await_merge(ln)
    assert "merged after 0s" in capsys.readouterr().out


@pytest.mark.parametrize("module", [merge, stall], ids=["merge", "stall"])
def test_the_merge_wait_never_hand_polls_ci(module):
    """merge.py, and stall.py where the wait acts on a stalled head, are where someone would
    "improve" the wait by adding a `gh pr checks --watch` or a `gh run watch`. await_ci owns
    the CI verdict: it is one shot per poll, derived from the required checks, and its
    `pending` IS the grace period. A textual guard because the failure is a command that
    never appears in any test's call log until it is already in production. `gh run rerun`
    starts a run and reads none, so it is the one `gh run` verb allowed."""
    text = Path(module.__file__).read_text()
    assert "gh pr checks" not in text
    assert not re.search(r'"run",\s*"(?!rerun")', text)
    assert "await_ci" in text
