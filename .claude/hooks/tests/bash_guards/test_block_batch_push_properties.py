"""A shell redirection after `git push` never changes the refspecs `block-batch-push` reads.

Run: uv run pytest .claude/hooks/tests/bash_guards/test_block_batch_push_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st
from test_block_batch_push import arm

CURRENT = "worktree-fanout-12403"

_BRANCH = st.from_regex(r"[a-z][a-z0-9-]{0,12}(/[a-z0-9-]{1,8})?", fullmatch=True)
_REFSPEC = st.one_of(
    _BRANCH,
    st.builds(lambda b: f"HEAD:{b}", _BRANCH),
    st.builds(lambda b: f"+HEAD:refs/heads/{b}", _BRANCH),
    st.just("HEAD"),
)
_FLAGS = st.lists(
    st.sampled_from(["-u", "--force-with-lease", "-f", "--delete", "--follow-tags"]),
    max_size=3,
)
_PUSH = st.builds(
    lambda flags, remote, specs: [*flags, remote, *specs],
    _FLAGS,
    st.sampled_from(["origin", "upstream"]),
    st.lists(_REFSPEC, max_size=3),
)
_FD = st.sampled_from(["", "1", "2", "&"])
_TARGET = st.sampled_from(["/dev/null", "out.log", "push.txt", "&1", "&2"])
_REDIRECTION = st.one_of(
    st.builds(
        lambda fd, op, t: [f"{fd}{op}{t}"], _FD, st.sampled_from([">", ">>"]), _TARGET
    ),
    st.builds(
        lambda fd, op, t: [f"{fd}{op}", t], _FD, st.sampled_from([">", ">>"]), _TARGET
    ),
    st.builds(lambda t: [f"<{t}"], _TARGET),
    st.builds(lambda t: ["<", t], _TARGET),
)


@given(_PUSH, st.lists(_REDIRECTION, min_size=1, max_size=3), st.data())
def test_a_redirection_anywhere_in_a_push_keeps_its_destinations(
    push, redirections, data
):
    units = [[word] for word in push]
    for words in redirections:
        units.insert(data.draw(st.integers(min_value=0, max_value=len(units))), words)
    with_redirections = [word for unit in units for word in unit]
    assert arm.refspec_destinations(
        with_redirections, CURRENT
    ) == arm.refspec_destinations(push, CURRENT)
