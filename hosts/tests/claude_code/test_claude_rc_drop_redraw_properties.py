"""Properties of the redraw filter: the session title is arbitrary text the operator typed."""

from hypothesis import given
from hypothesis import strategies as st
from test_claude_rc_drop_redraw import run_filtered

_TITLE = st.text(
    alphabet=st.characters(
        blacklist_categories=("Cs",), blacklist_characters="\n\r\x00"
    ),
    max_size=80,
)


@given(session=st.from_regex(r"[A-Za-z0-9]{24}", fullmatch=True), title=_TITLE)
def test_the_title_line_drops_whatever_the_title(session: str, title: str):
    line = f"     \x1b]8;;https://claude.ai/code/session_{session}?from=cli\x07{title}\x1b]8;;\x07\n"
    assert run_filtered(line) == ("", 0)


@given(
    clock=st.from_regex(r"[0-2][0-9]:[0-5][0-9]:[0-5][0-9]", fullmatch=True),
    up=st.integers(1, 9),
)
def test_a_completed_session_still_lands_at_any_time(clock: str, up: int):
    line = f" \x1b[{up}A\x1b[J[{clock}] Session completed (1h 2m 3s) cse_01U9VNvoDzooJ9d3WKhVn6fd\n"
    assert run_filtered(line) == (line, 0)
