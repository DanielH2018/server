"""Properties of `stale_feeds`, the verdict `/health` answers from.

Run: uv run pytest k8s/roles/ical-proxy/tests/test_feed_staleness_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

import ical_proxy as app

KEYS = ("1", "2", "4")
times = st.floats(0, 1e7, allow_nan=False)
intervals = st.integers(1, 86_400)


@given(started=times, interval=intervals, within=st.floats(0, 1, allow_nan=False))
def test_a_feed_that_never_refreshed_is_fresh_until_the_pod_has_run_past_the_limit(
    started, interval, within
):
    limit = app.STALE_AFTER_INTERVALS * interval
    assert app.stale_feeds(["1"], {}, started, started + within * limit, interval) == []
    assert app.stale_feeds(["1"], {}, started, started + limit + 1, interval) == ["1"]


@given(stamp=times, interval=intervals, passes=st.floats(0, 1, allow_nan=False))
def test_a_feed_refreshed_within_the_limit_is_never_stale(stamp, interval, passes):
    now = stamp + passes * app.STALE_AFTER_INTERVALS * interval
    assert app.stale_feeds(["1"], {"1": stamp}, 0.0, now, interval) == []


@given(
    stamps=st.dictionaries(st.sampled_from(KEYS), times), now=times, interval=intervals
)
def test_only_the_configured_keys_are_judged(stamps, now, interval):
    assert app.stale_feeds([], stamps, 0.0, now, interval) == []
