"""`block-batch-push`'s refusal names a way through that the guard then allows.

Run: uv run pytest .claude/hooks/tests/bash_guards/test_block_batch_push_properties.py
"""

import os
import re
from unittest import mock

from _hook_testing import load_hook
from hypothesis import given
from hypothesis import strategies as st
from lib.worktree_owner import WORKTREE_PREFIX_ENV, branch_prefix

arm = load_hook("block-batch-push")

_BATCH = st.from_regex(
    r"(?:[a-z][a-z-]{0,12}-)?[0-9]{1,6}(?:-[0-9]{1,6}){0,2}", fullmatch=True
)
_BRANCH = st.from_regex(r"[A-Za-z0-9][A-Za-z0-9_./+-]{0,40}", fullmatch=True)


_RENAME = re.compile(r"`git branch -m (\S+) (\S+)`")


@given(
    batch=_BATCH,
    current=_BRANCH,
    destination=_BRANCH,
    prefix=st.sampled_from(["", "claude", "bot-2"]),
)
def test_from_another_branch_the_refusal_names_a_rename_the_guard_and_github_accept(
    batch, current, destination, prefix
):
    if arm.own_branch(batch, current) is not None:
        return
    with mock.patch.dict(os.environ, {WORKTREE_PREFIX_ENV: prefix}):
        reason = arm._refusal(destination, current, batch)
    found = _RENAME.search(reason)
    assert found is not None
    assert found.group(1) == current
    renamed = found.group(2)
    assert arm.own_branch(batch, renamed) == renamed
    assert branch_prefix(renamed) == prefix
