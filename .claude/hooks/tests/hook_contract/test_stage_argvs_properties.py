"""`_hook_common.stage_argvs` returns a stage's argv, whatever redirections and quoting it carries.

Run: uv run pytest .claude/hooks/tests/hook_contract/test_stage_argvs_properties.py
"""

import os
import shlex
import sys

from hypothesis import given
from hypothesis import strategies as st

sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

from _hook_common import stage_argvs

_WORD = st.one_of(
    st.from_regex(r"[A-Za-z0-9_./:+@=-]{1,16}", fullmatch=True),
    st.text(
        st.characters(min_codepoint=32, max_codepoint=126), min_size=1, max_size=12
    ),
    st.sampled_from([">", "<", "2>&1", "> out", ">>", "&>x"]),
)
_FD = st.sampled_from(["", "1", "2", "&"])
_OPERATOR = st.sampled_from([">", ">>"])
_FILE = st.sampled_from(["/dev/null", "out.log", "push.txt", "'a b'"])
_REDIRECTION = st.one_of(
    st.builds(lambda fd, op, t: f"{fd}{op}{t}", _FD, _OPERATOR, _FILE),
    st.builds(lambda fd, op, t: f"{fd}{op} {t}", _FD, _OPERATOR, _FILE),
    st.builds(
        lambda fd, n: f"{fd}>&{n}",
        st.sampled_from(["", "1", "2"]),
        st.sampled_from("12"),
    ),
    st.builds(lambda t: f"<{t}", _FILE),
    st.builds(lambda t: f"< {t}", _FILE),
)


@given(
    st.lists(_WORD, min_size=1, max_size=8),
    st.lists(_REDIRECTION, min_size=0, max_size=3),
    st.data(),
)
def test_a_stage_reads_as_its_argv_with_any_quoting_and_redirections(
    argv, redirections, data
):
    units = [shlex.quote(word) for word in argv]
    for redirection in redirections:
        units.insert(
            data.draw(st.integers(min_value=0, max_value=len(units))), redirection
        )
    assert stage_argvs(" ".join(units)) == [argv]
