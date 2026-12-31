"""Properties of how `land.sh --status` ends a live record from its host's verdict log.

The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_status_endings_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.land_status import Record
from deploy_tools.land_lib.outcome import Verdict
from deploy_tools.land_lib.record_endings import Logged, ended_by_log

PR = "11800"


def _record(since: float) -> Record:
    return Record(
        pr=PR,
        host="daniel-server",
        pid=1,
        state=State.PROMOTING,
        since=since,
        history=((State.MASTER_CI, since - 20),),
        progress=None,
        verdict="",
        reason="",
        cause="",
        tags=(),
        next="",
        merged_at=since - 30,
    )


@given(
    since=st.floats(min_value=1e9, max_value=2e9),
    offset=st.integers(min_value=-5000, max_value=5000),
    verdict=st.sampled_from(list(Verdict)),
)
def test_a_logged_verdict_ends_the_record_exactly_when_logged_after_its_state(
    since, offset, verdict
):
    at = int(since) + offset
    entry = Logged(PR, at, 0, f"VERDICT: {verdict} (PR #{PR})", "")
    ended = ended_by_log(_record(since), entry)
    if at < int(since):
        assert ended is None
        return
    assert ended is not None
    assert (ended.state, ended.verdict, ended.since) == (State.VERDICT, verdict, at)
    assert ended.history[-1] == (State.PROMOTING, since)


@given(
    line=st.text(max_size=60).filter(lambda s: not s.startswith("VERDICT: ")),
    other=st.integers(min_value=1, max_value=99999).map(str).filter(lambda p: p != PR),
)
def test_a_line_without_a_verdict_or_of_another_pr_ends_nothing(line, other):
    later = 2_000_000_000
    assert ended_by_log(_record(1.8e9), Logged(PR, later, 0, line, "")) is None
    settled = Logged(other, later, 0, "VERDICT: settled (x)", "")
    assert ended_by_log(_record(1.8e9), settled) is None
