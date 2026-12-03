"""Every reader of DEPLOY_HOLD decides an empty, padded or absent value the way promote does.

The oracle is promote's rule, read off the drawn value and never off `parse_hold`: promotion
proceeds only while the value stripped of whitespace is `none`, and only a value that is
neither `none` nor empty names a hold. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/release/test_forge_state_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools import forge_state
from deploy_tools.land_lib.pin_gate import hold_problem
from diagnostics.probe_lib.landing_blockers import blockers

_PADDING = st.text(alphabet=" \t\n", max_size=3)
_CORE = st.one_of(
    st.sampled_from(["none", "", "None", "nonee", "abc123 failed=monitor-bridge"]),
    st.text(max_size=20),
)
VALUES = st.one_of(
    st.none(),
    st.builds(lambda left, core, right: left + core + right, _PADDING, _CORE, _PADDING),
)


@given(VALUES)
def test_parse_hold_reads_only_none_as_clear_and_only_a_named_hold_as_a_reason(value):
    stripped = None if value is None else value.strip()
    hold = forge_state.parse_hold(value)
    assert hold.clear == (stripped == "none")
    assert hold.reason == (stripped if stripped not in (None, "", "none") else None)


@given(VALUES)
def test_the_pin_gate_and_the_landing_probe_stop_exactly_when_promote_does(value):
    stops = value is None or value.strip() != "none"
    assert (hold_problem(value) != "") == stops
    if value is not None:
        assert bool(blockers({"promote": {"deploy_hold": value}})) == stops
