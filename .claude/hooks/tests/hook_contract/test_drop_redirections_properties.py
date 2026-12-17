"""`_hook_common.drop_redirections` returns a stage's argv, whatever redirections it carries.

Run: uv run pytest .claude/hooks/tests/hook_contract/test_drop_redirections_properties.py
"""

import os
import sys

from hypothesis import given
from hypothesis import strategies as st

sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

from _hook_common import drop_redirections

_WORD = st.from_regex(r"[A-Za-z0-9_./:+@=-]{1,16}", fullmatch=True)
_FD = st.sampled_from(["", "1", "2", "&"])
_OPERATOR = st.sampled_from([">", ">>"])
_TARGET = st.sampled_from(["/dev/null", "out.log", "push.txt", "&1", "&2"])
_REDIRECTION = st.one_of(
    st.builds(lambda fd, op, t: [f"{fd}{op}{t}"], _FD, _OPERATOR, _TARGET),
    st.builds(lambda fd, op, t: [f"{fd}{op}", t], _FD, _OPERATOR, _TARGET),
    st.builds(lambda t: [f"<{t}"], _TARGET),
    st.builds(lambda t: ["<", t], _TARGET),
)


@given(
    st.lists(_WORD, max_size=8),
    st.lists(_REDIRECTION, min_size=1, max_size=3),
    st.data(),
)
def test_a_redirection_anywhere_in_a_stage_leaves_its_argv(argv, redirections, data):
    units = [[word] for word in argv]
    for words in redirections:
        units.insert(data.draw(st.integers(min_value=0, max_value=len(units))), words)
    assert drop_redirections([word for unit in units for word in unit]) == argv
