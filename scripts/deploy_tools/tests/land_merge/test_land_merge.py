"""--arm-merge and --await-merge, driven directly against a fake gh.

The failure the await half guards is a landing that SITS: a PR never merges from
CONFLICTING or from a red PR CI, and GitHub reports neither in `state`, so the loop burned
the 2700s budget and printed merge-timeout. The accept halves matter as much: GitHub
serves `mergeable: UNKNOWN` until it computes mergeability, and await_ci answers `pending`
until a required check registers.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_merge.py
"""

import subprocess
from dataclasses import replace

import pytest

from _land_fakes import Fakes
from deploy_tools.land_lib import closing_keywords, merge
from deploy_tools.land_lib.outcome import Outcome

_OPEN = {"state": "OPEN", "title": "Bump vale to 3.19.0", "body": "Closes #12\n"}


def _wait(states: list[str]):
    return [
        {"state": s, "mergeable": m, "headRefOid": h}
        for s, m, h in (x.split() for x in states)
    ]


def test_arm_merge_is_a_no_op_on_a_merged_pr(landing):
    ln, calls = landing(
        Fakes(
            gh_views={"state,title,body,reviewDecision": {**_OPEN, "state": "MERGED"}}
        )
    )
    merge.arm_merge(ln)
    assert not [c for c in calls if c[0] == "gh"]
    # A landing stopped after this point names a re-run, because the PR has merged.
    assert ln.ledger.t_merged is not None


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
    assert closing_keywords.stray_closing_refs(body) == [body]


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
    assert closing_keywords.stray_closing_refs(body) == []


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


@pytest.mark.parametrize(
    "states, verdict",
    [
        (["OPEN CONFLICTING dead", "OPEN CONFLICTING dead"], "merge-conflict"),
        (
            [
                "OPEN CONFLICTING dead",
                "OPEN MERGEABLE dead",
                "OPEN CONFLICTING dead",
                "CLOSED MERGEABLE dead",
            ],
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


@pytest.mark.parametrize("ci_rc, names_the_rerun", [(75, True), (3, False)])
def test_the_merge_budget_names_a_head_ci_never_decided(
    landing, ci_rc, names_the_rerun
):
    """A cancelled or draft-skipped run on the head waits out the budget. The message
    is the only difference from an undocumented code's timeout, so it is asserted."""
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
