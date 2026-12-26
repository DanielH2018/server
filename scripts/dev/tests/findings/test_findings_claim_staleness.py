"""When a claim expires.

The pairing matters: a rule that calls everything stale and a rule that calls nothing
stale are indistinguishable from the passing side of a single test.
"""

from datetime import UTC, datetime, timedelta


from _findings_fakes import foreign_comment, make_issue, operator_comment, typed

from dev.findings_lib.claim import claim_is_live, claim_states
from dev.findings_lib.issue_model import claim_comment, release_comment
from lib.proc_testing import live_session_lock
from lib.worktrees import Worktree, memoised_merged

WT = "worktree-issue-1132"
NOW = datetime(2026, 9, 21, 12, 0, 0, tzinfo=UTC)
PATH = "/home/ubuntu/server/.claude/worktrees/issue-1132"


def _issue(number, comments):
    """An issue carrying ``comments``, parsed."""
    return typed(make_issue(number, comments=comments))


def _claimed(worktree=WT, created=None):
    """The operator's claim comment on ``worktree``, optionally aged."""
    fields = {"createdAt": created} if created else {}
    return operator_comment(claim_comment(worktree, None, "t"), **fields)


def _released(worktree=WT, created=None):
    """The operator's release comment for ``worktree``, optionally aged."""
    fields = {"createdAt": created} if created else {}
    return operator_comment(release_comment(worktree, "t", None), **fields)


DEAD_OWNER = "claude session x (pid 999999 start 999999)"


def _tree(locked=True, reason=DEAD_OWNER, branch=WT):
    return Worktree(
        path=PATH, head="abc1234", branch=branch, locked=locked, lock_reason=reason
    )


def _never(_arg):
    return False


def _always(_arg):
    return True


def test_claim_is_not_stale_when_its_worktree_is_dirty_with_a_dead_owner():
    live, reason = claim_is_live(WT, [_tree()], dirty=_always, merged=_never)
    assert live is True
    assert "uncommitted" in reason


def test_claim_is_live_while_a_session_still_holds_the_worktree_lock():
    alive = _tree(reason=live_session_lock())
    live, reason = claim_is_live(WT, [alive], dirty=_never, merged=_always)
    assert live is True
    assert "in use" in reason


def test_claim_is_live_when_its_worktree_is_clean_but_unmerged():
    live, _ = claim_is_live(WT, [_tree(locked=False)], dirty=_never, merged=_never)
    assert live is True


def test_claim_states_reports_one_row_per_claimed_issue_and_skips_the_rest():
    issues = [
        _issue(1132, [_claimed()]),
        _issue(1140, []),
    ]
    rows = claim_states(issues, [_tree()], dirty=_always, merged=_never)
    assert [r.number for r in rows] == [1132]
    assert rows[0].worktree == WT
    assert rows[0].live is True
    assert rows[0].age_days is None  # the fixture comment carries no createdAt


def test_age_days_computed_from_createdAt():
    """Verify age_days is computed from the claim comment's createdAt.

    This test proves the computing path of age_days is active. If the path is neutered
    (e.g. `Claim.age_days` returns None as its first line), this test fails.
    """

    # Create a comment with createdAt timestamp from 5 days ago.
    five_days_ago = (NOW - timedelta(days=5)).isoformat()

    issues = [_issue(1132, [_claimed(created=five_days_ago)])]
    rows = claim_states(issues, [_tree()], dirty=_always, merged=_never, now=NOW)
    assert len(rows) == 1
    assert rows[0].age_days == 5


def test_age_days_from_currently_open_episode_after_claim_release_reclaim():
    """Verify age_days comes from the current episode, not the first claim.

    A worktree that claims, releases, then reclaims the same issue should report
    the age from the third comment (the reclaim), not the first comment (the original claim).
    """

    # First claim (5 days ago), then release (3 days ago), then reclaim (1 day ago).
    five_days_ago = (NOW - timedelta(days=5)).isoformat()
    three_days_ago = (NOW - timedelta(days=3)).isoformat()
    one_day_ago = (NOW - timedelta(days=1)).isoformat()

    issues = [
        _issue(
            2000,
            [
                _claimed(created=five_days_ago),
                _released(created=three_days_ago),
                _claimed(created=one_day_ago),
            ],
        )
    ]
    rows = claim_states(
        issues, [_tree(branch=WT)], dirty=_always, merged=_never, now=NOW
    )
    assert len(rows) == 1
    # The age should come from the reclaim (1 day ago), not the first claim (5 days ago).
    assert rows[0].age_days == 1


def test_age_days_returns_none_for_naive_datetime():
    """Verify age_days returns None when createdAt is a naive datetime.

    A date-only string like "2026-09-01" parses as a naive datetime. The subtraction
    against an aware `now` would raise TypeError, which is caught and treated as
    None.
    """
    # A date-only string (naive datetime).
    issues = [_issue(1132, [_claimed(created="2026-09-01")])]
    rows = claim_states(issues, [_tree()], dirty=_always, merged=_never)
    assert len(rows) == 1
    assert rows[0].age_days is None


def _raises_missing_dir(arg):
    """What `lib.git.git_dirty` does on a prunable worktree: git with check=True, no cwd."""
    raise FileNotFoundError(2, "No such file or directory", str(arg))


def test_a_prunable_worktree_holds_its_claim_instead_of_crashing():
    """The accepting half: an unreadable worktree is a held claim, not a traceback.

    `git worktree list --porcelain` keeps listing a worktree whose directory was removed by
    hand, so `dirty` runs git in a directory that does not exist and raises. That took
    `claims`, `reap` and `next` down at once under an error blaming gh.
    """
    live, reason = claim_is_live(
        WT, [_tree()], dirty=_raises_missing_dir, merged=_never
    )
    assert live is True
    assert "unreadable" in reason
    assert "git worktree prune" in reason


def test_the_age_of_a_claim_ignores_a_foreign_comment_between_its_episodes():
    """The age of a claim must skip exactly what the claim fold skips.

    A foreign `Released:` between the operator's claim and now would, if folded, close the
    episode the age is measuring — so the row would age the claim from a later
    comment than the one the register thinks is current, or report no age at all.
    """
    five_days_ago = (NOW - timedelta(days=5)).isoformat()
    two_days_ago = (NOW - timedelta(days=2)).isoformat()
    issues = [
        _issue(
            1132,
            [
                _claimed(created=five_days_ago),
                foreign_comment(
                    release_comment(WT, "t", "not mine"), createdAt=two_days_ago
                ),
            ],
        )
    ]
    rows = claim_states(issues, [_tree()], dirty=_always, merged=_never, now=NOW)
    assert [r.worktree for r in rows] == [WT]
    assert rows[0].age_days == 5


def test_an_unlocked_merged_clean_tree_no_process_works_in_is_stale():
    tree = _tree(locked=False, reason="")
    live, reason = claim_is_live(WT, [tree], dirty=_never, merged=_always, held=_never)
    assert live is False
    assert "merged, clean, unlocked" in reason


def _counting_ask():
    """(ask, calls): an `is_merged` stand-in that records every call it is asked to make."""
    calls: list[tuple[str, str, str]] = []

    def ask(repo, head, branch=""):
        calls.append((repo, head, branch))
        return False

    return ask, calls


def test_two_different_worktrees_each_get_their_own_answer():
    """The rejecting half: the memo is keyed on the TREE, so it must not answer for another.

    A cache ignoring its key would return one verdict for every worktree, which is how a
    live orchestrator would read as merged and have its claims reaped.
    """
    ask, calls = _counting_ask()
    merged = memoised_merged("/repo", ask)
    one = Worktree(path="/w/one", head="abc", branch="b1", locked=False)
    two = Worktree(path="/w/two", head="def", branch="b2", locked=False)
    merged(one)
    merged(two)
    merged(one)
    assert calls == [("/repo", "abc", "b1"), ("/repo", "def", "b2")]


AGENT_WT = "worktree-claude+issue-1132"


def test_an_agent_users_claim_is_held_when_the_operator_reads_it():
    live, reason = claim_is_live(AGENT_WT, [], dirty=_never, merged=_never)
    assert live is True
    assert "held by another user's clone (claude)" in reason


def test_the_agent_users_own_claim_with_no_worktree_is_still_stale(monkeypatch):
    monkeypatch.setenv("CLAUDE_WORKTREE_PREFIX", "claude")
    live, reason = claim_is_live(AGENT_WT, [], dirty=_never, merged=_never)
    assert live is False
    assert "no worktree" in reason
