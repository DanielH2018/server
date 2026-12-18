"""`block-batch-push`'s refusal names a way through that the guard then allows.

Run: uv run pytest .claude/hooks/tests/bash_guards/test_block_batch_push_properties.py
"""

import importlib.util
import os
import sys

from hypothesis import given
from hypothesis import strategies as st

_HOOKS = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _HOOKS)  # the arm imports _hook_common

_spec = importlib.util.spec_from_file_location(
    "block_batch_push", os.path.join(_HOOKS, "block-batch-push.py")
)
assert _spec and _spec.loader
arm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(arm)

_BATCH = st.from_regex(
    r"(?:[a-z][a-z-]{0,12}-)?[0-9]{1,6}(?:-[0-9]{1,6}){0,2}", fullmatch=True
)
_BRANCH = st.from_regex(r"[A-Za-z0-9][A-Za-z0-9_./+-]{0,40}", fullmatch=True)


@given(batch=_BATCH, current=_BRANCH, destination=_BRANCH)
def test_from_another_branch_the_refusal_names_a_rename_the_guard_accepts(
    batch, current, destination
):
    if arm.own_branch(batch, current) is not None:
        return
    reason = arm._refusal(destination, current, batch)
    rename = f"`git branch -m {current} worktree-fanout-{batch}`"
    assert rename in reason
    assert arm.own_branch(batch, f"worktree-fanout-{batch}") is not None


@given(batch=_BATCH, prefix=st.sampled_from(["", "claude+"]), destination=_BRANCH)
def test_on_the_batchs_branch_the_refusal_names_that_branch_and_no_rename(
    batch, prefix, destination
):
    current = f"worktree-{prefix}fanout-{batch}"
    reason = arm._refusal(destination, current, batch)
    assert "git branch -m" not in reason
    assert f"`git push -u origin {current}`" in reason
    assert f"`gh pr create --head {current}`" in reason
