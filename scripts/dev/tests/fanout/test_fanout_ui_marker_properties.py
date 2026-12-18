"""`runs_ui_marker` over generated pytest command lines.

A `-m` expression selects the `ui` marker unless `not` negates it, however the expression is
quoted and whatever other markers it names. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_ui_marker_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from dev.fanout_lib.launch_gates import runs_ui_marker

_OTHER_MARKERS = st.lists(
    st.sampled_from(["image", "slow", "ui_smoke", "live"]), max_size=3
)
_QUOTES = st.sampled_from(["'", '"'])
_WRAP = st.sampled_from(["pytest {} -n0", "`uv run pytest {}`", "`{}`"])


@given(others=_OTHER_MARKERS, quote=_QUOTES, wrap=_WRAP, negated=st.booleans())
def test_a_marker_expression_selects_ui_unless_not_negates_it(
    others: list[str], quote: str, wrap: str, negated: bool
):
    ui = "not ui" if negated else "ui"
    expression = " and ".join([ui, *(f"not {m}" for m in others)])
    body = wrap.format(f"-m {quote}{expression}{quote}")
    assert runs_ui_marker(body) is not negated
