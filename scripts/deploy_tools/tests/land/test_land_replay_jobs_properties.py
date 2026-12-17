"""Properties of the jobs the replay counts for a run GitHub listed the jobs of, over generated runs.

The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_replay_jobs_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.sim import jobs

_SPAN = st.tuples(st.integers(0, 3600), st.integers(1, 3600)).map(
    lambda s: (float(s[0]), float(s[0] + s[1]))
)
_RUN = st.builds(
    lambda spans, length: jobs.ActionsRun(0.0, float(length), True, tuple(spans)),
    st.lists(_SPAN, min_size=1, max_size=25),
    st.integers(1, 4000),
)


def _open(run: jobs.ActionsRun, now: float) -> int:
    return sum(1 for created, done in run.job_spans if created <= now < done)


@given(_RUN, st.integers(0, 4000))
def test_a_listed_run_counts_its_open_jobs_or_its_peak_while_young(run, at):
    now = float(at)
    counted = jobs.actions_jobs([run], now)
    if not run.started <= now < run.ended:
        assert counted == 0
    elif now - run.started < queue_machine.RUN_FANOUT_S:
        assert counted == max(_open(run, now), queue_machine.RUN_PEAK_JOBS)
    else:
        assert counted == _open(run, now)


@given(_RUN, st.integers(-3600, 3600), st.integers(1, 4000), st.integers(0, 3999))
def test_a_moved_run_counts_the_jobs_it_counted_at_the_same_age(
    run, start, length, age
):
    moved = run.moved(float(start), float(length))
    if age >= min(length, run.ended - run.started):
        return
    assert jobs.actions_jobs([moved], start + age) == jobs.actions_jobs([run], age)
