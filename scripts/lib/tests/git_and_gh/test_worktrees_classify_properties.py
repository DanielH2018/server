"""`lib.worktrees.classify` over every combination of worktree state a porcelain listing can hold.

A worktree that is dirty, or locked by a live owner, is never REMOVABLE. Making a tree dirty or
live-locked never moves it toward REMOVABLE. A merged, clean tree on a branch with no live lock
is REMOVABLE, so the two properties above cannot pass by classing everything KEEP. The trees come
from `git worktree list --porcelain` text, so detached, locked and prunable entries are in the
draw. The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/lib/tests/git_and_gh/test_worktrees_classify_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from lib.worktrees import REMOVABLE, Worktree, classify, parse_worktree_list

_NAME = st.text(alphabet="abcdefghij-_", min_size=1, max_size=8)
_REASON = st.text(
    alphabet=st.characters(blacklist_categories=("Cs", "Cc", "Zl", "Zp")), max_size=30
)


@st.composite
def _tree(draw) -> Worktree:
    """One worktree as `git worktree list --porcelain` prints it, parsed back."""
    lines = [
        f"worktree /w/{draw(_NAME)}",
        f"HEAD {draw(st.text(alphabet='0123456789abcdef', min_size=40, max_size=40))}",
    ]
    lines.append(
        f"branch refs/heads/{draw(_NAME)}" if draw(st.booleans()) else "detached"
    )
    if draw(st.booleans()):
        reason = draw(_REASON)
        lines.append(f"locked {reason}" if reason else "locked")
    if draw(st.booleans()):
        lines.append("prunable gitdir file points to non-existent location")
    (tree,) = parse_worktree_list("\n".join(lines) + "\n")
    return tree


def _removable(tree: Worktree, merged: bool, dirty: bool, live: bool) -> bool:
    verdict, _reason = classify(tree, merged, dirty, lock_live=lambda _tree: live)
    return verdict == REMOVABLE


@given(tree=_tree(), merged=st.booleans(), dirty=st.booleans(), live=st.booleans())
def test_a_dirty_or_live_locked_tree_is_never_removable(
    tree: Worktree, merged: bool, dirty: bool, live: bool
):
    if dirty or (tree.locked and live):
        assert not _removable(tree, merged, dirty, live)


@given(
    tree=_tree(),
    merged=st.booleans(),
    dirty=st.booleans(),
    live=st.booleans(),
    more_dirty=st.booleans(),
    more_live=st.booleans(),
)
def test_making_a_tree_dirty_or_live_never_makes_it_more_removable(
    tree: Worktree,
    merged: bool,
    dirty: bool,
    live: bool,
    more_dirty: bool,
    more_live: bool,
):
    worse = _removable(tree, merged, dirty or more_dirty, live or more_live)
    assert not worse or _removable(tree, merged, dirty, live)


@given(tree=_tree())
def test_a_merged_clean_tree_with_no_live_lock_on_a_branch_is_removable(
    tree: Worktree,
):
    assert _removable(tree, merged=True, dirty=False, live=False) == (
        tree.branch is not None
    )
