"""Properties of `stale_feeds`, the verdict `/health` answers from.

Times are whole seconds, so `now - stamp` is exact and the limit boundary itself is tested.

Run: uv run pytest k8s/roles/ical-proxy/tests/test_feed_staleness_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

import ical_proxy as app

KEYS = ("1", "2", "4")
times = st.integers(0, 10**7).map(float)
intervals = st.integers(1, 86_400)
fractions = st.fractions(0, 1)


@given(started=times, interval=intervals, within=fractions)
def test_a_feed_that_never_refreshed_is_fresh_until_the_pod_has_run_past_the_limit(
    started, interval, within
):
    limit = app.STALE_AFTER_INTERVALS * interval
    fresh_until = started + int(within * limit)
    assert app.stale_feeds(["1"], {}, started, fresh_until, interval) == []
    assert app.stale_feeds(["1"], {}, started, started + limit + 1, interval) == ["1"]


@given(stamp=times, interval=intervals, passes=fractions)
def test_a_feed_refreshed_within_the_limit_is_never_stale(stamp, interval, passes):
    now = stamp + int(passes * app.STALE_AFTER_INTERVALS * interval)
    assert app.stale_feeds(["1"], {"1": stamp}, 0.0, now, interval) == []


@given(
    stamps=st.dictionaries(st.sampled_from(KEYS), times), now=times, interval=intervals
)
def test_only_the_configured_keys_are_judged(stamps, now, interval):
    assert app.stale_feeds([], stamps, 0.0, now, interval) == []
