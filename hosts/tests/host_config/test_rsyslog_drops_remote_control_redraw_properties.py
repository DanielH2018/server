"""Properties of the Remote Control rule: the session title is arbitrary text the operator typed."""

from hypothesis import given
from hypothesis import strategies as st
from test_rsyslog_drops_remote_control_redraw import drops

_TITLE = st.text(alphabet=st.characters(blacklist_characters='"\n'), max_size=80)


@given(session=st.from_regex(r"[A-Za-z0-9]{24}", fullmatch=True), title=_TITLE)
def test_the_title_line_drops_whatever_the_title(session: str, title: str):
    line = f"     #033]8;;https://claude.ai/code/session_{session}?from=cli#007{title}#033]8;;#007"
    assert drops("claude", line)


@given(
    clock=st.from_regex(r"[0-2][0-9]:[0-5][0-9]:[0-5][0-9]", fullmatch=True),
    up=st.integers(1, 9),
)
def test_a_completed_session_still_lands_at_any_time(clock: str, up: int):
    line = f" #033[{up}A#033[J[{clock}] Session completed (1h 2m 3s) cse_01U9VNvoDzooJ9d3WKhVn6fd"
    assert not drops("claude", line)
