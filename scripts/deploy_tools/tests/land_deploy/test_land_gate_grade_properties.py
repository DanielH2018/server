"""Properties of `gate_grade.grade` and `gate_grade.declared`.

A failed gate ends a landing green only when the PR declared every failing input of every
failed tag and no tag went ungraded. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_gate_grade_properties.py
"""

from hypothesis import example, given
from hypothesis import strategies as st

from deploy_tools.land_lib.gate_grade import KEY, Outage, declared, grade
from deploy_tools.land_lib.health_gate import Failure, GateResult
from deploy_tools.land_lib.outcome import Cause, Verdict

_tags = st.sampled_from(["airflow", "sonarr", "traefik"])
_inputs = st.sampled_from(["SchedulerDown", "http://a:1/health", "https://b"])
_outages = st.sets(st.builds(Outage, _tags, _inputs))


@st.composite
def _results(draw) -> GateResult:
    """Any answer `health_gate.gate` or a failed snapshot can give."""
    named = draw(st.dictionaries(_tags, st.frozensets(_inputs)))
    failures = tuple(Failure(t, i) for t, i in named.items())
    stale = draw(st.booleans())
    unreadable = stale or draw(st.booleans())
    settled = not (failures or unreadable) and draw(st.booleans())
    return GateResult(settled, [], unreadable, stale, failures)


@given(_results(), _outages, st.sets(_tags))
@example(GateResult(False, []), set(), {"airflow"})
@example(
    GateResult(False, [], failures=(Failure("airflow"),)),
    {Outage("airflow", "SchedulerDown")},
    set(),
)
def test_a_landing_is_green_only_when_every_failing_input_is_declared(
    result, outages, unreached
):
    got = grade(result, outages, unreached)
    covered = all(
        f.inputs and all(Outage(f.tag, i) in outages for i in f.inputs)
        for f in result.failures
    )
    assert (got.verdict == Verdict.SETTLED) == result.settled
    assert (got.verdict == Verdict.INTENDED_OUTAGE) == (
        bool(result.failures) and covered and not result.unreadable
    )


@given(_results(), _outages, st.sets(_tags))
@example(
    GateResult(
        False,
        [],
        failures=(
            Failure("airflow", frozenset({"SchedulerDown"})),
            Failure("sonarr"),
        ),
    ),
    {Outage("airflow", "SchedulerDown")},
    {"sonarr"},
)
def test_outside_diff_means_the_diff_reached_no_unhealthy_tag(
    result, outages, unreached
):
    got = grade(result, outages, unreached)
    if got.cause == Cause.OUTSIDE_DIFF:
        assert got.verdict == Verdict.UNHEALTHY
        assert result.failures and {f.tag for f in result.failures} <= unreached
        assert not result.unreadable


_token = st.text(st.characters(categories=["L", "N", "P", "S"]), min_size=1)
_prose = st.lists(st.sampled_from(["", "Why.", "Refs #1", f"The {KEY}: line", KEY]))


@given(st.sets(st.builds(Outage, _token, _token)), _prose, _prose)
def test_a_message_declares_exactly_its_own_lines(outages, before, after):
    lines = [f"{KEY}: {o.tag} {o.input}" for o in outages]
    assert declared("\n".join([*before, *lines, *after])) == outages
