"""Properties of `gate_grade.grade`.

A landing is green only when the gate settled, and `outside-diff` only when the diff reached no
unhealthy tag. The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_gate_grade_properties.py
"""

from hypothesis import example, given
from hypothesis import strategies as st

from deploy_tools.land_lib.gate_grade import grade
from deploy_tools.land_lib.health_gate import Failure, GateResult
from deploy_tools.land_lib.outcome import Cause, Verdict

_tags = st.sampled_from(["airflow", "sonarr", "traefik"])


@st.composite
def _results(draw) -> GateResult:
    """Any answer `health_gate.gate` or a failed snapshot can give."""
    failures = tuple(Failure(tag) for tag in draw(st.sets(_tags)))
    unreadable = draw(st.booleans())
    settled = not (failures or unreadable) and draw(st.booleans())
    return GateResult(settled, [], unreadable, failures)


@given(_results(), st.sets(_tags))
@example(GateResult(False, []), {"airflow"})
def test_a_landing_is_green_only_when_the_gate_settled(result, unreached):
    got = grade(result, unreached)
    assert (got.verdict == Verdict.SETTLED) == result.settled
    assert (got.verdict == Verdict.DEFERRED) == (
        result.unreadable and not result.failures
    )


@given(_results(), st.sets(_tags))
@example(
    GateResult(False, [], failures=(Failure("airflow"), Failure("sonarr"))), {"sonarr"}
)
def test_outside_diff_means_the_diff_reached_no_unhealthy_tag(result, unreached):
    got = grade(result, unreached)
    if got.cause == Cause.OUTSIDE_DIFF:
        assert got.verdict == Verdict.UNHEALTHY
        assert result.failures and {f.tag for f in result.failures} <= unreached
        assert not result.unreadable
