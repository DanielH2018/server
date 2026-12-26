"""Properties of `landing_code`, which reads a lander unit's landing back as land.sh's exit code.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_handoff_properties.py
"""

from hypothesis import example, given
from hypothesis import strategies as st

from deploy_tools.land_lib.handoff import LAND_CODES, landing_code
from deploy_tools.land_lib.outcome import Cause
from lib.exit_codes import LAND_FAILED, LAND_NEEDS_APPROVAL

_recorded = st.one_of(st.integers(min_value=0, max_value=255).map(str), st.text())
_other_causes = st.one_of(
    st.just(""), st.sampled_from([c for c in Cause if c != Cause.NEEDS_APPROVAL])
)


@given(_recorded)
@example("0")
def test_an_unapproved_landing_keeps_its_code_whatever_systemd_shows(recorded):
    assert landing_code(Cause.NEEDS_APPROVAL, recorded) == LAND_NEEDS_APPROVAL


@given(_other_causes, _recorded)
@example("", "\u00b2")
def test_any_other_landing_reads_as_the_recorded_code_or_a_failure(cause, recorded):
    code = landing_code(cause, recorded)
    if recorded in map(str, LAND_CODES):
        assert str(code) == recorded
    else:
        assert code == LAND_FAILED
