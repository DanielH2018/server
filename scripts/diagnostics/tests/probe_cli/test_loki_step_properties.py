"""Property tests for when `probe.py loki-query` asks Loki for one value, and for which instant."""

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

from hypothesis import example, given
from hypothesis import strategies as st

from diagnostics.probe_lib import core
from diagnostics.probe_lib import subcommands

_SECONDS = st.integers(min_value=1, max_value=30 * 86400)
_ENDS = st.integers(min_value=1_700_000_000, max_value=1_900_000_000)


def _url(end: int, window: int, step: str) -> str:
    since, until = (
        datetime.fromtimestamp(at, UTC).isoformat() for at in (end - window, end)
    )
    argv = ["loki-query", 'sum(count_over_time({job="x"}[1d]))', "--step", step]
    argv += ["--since", since, "--until", until]
    return core.loki_request_url("", subcommands.build_parser().parse_args(argv))


@given(end=_ENDS, window=_SECONDS, extra=st.integers(min_value=0, max_value=86400))
@example(end=1_797_984_001, window=86400, extra=0)
def test_a_step_that_covers_the_window_reads_once_at_its_exact_end(end, window, extra):
    for step in (f"{window + extra}s", str(window + extra)):
        url = urlsplit(_url(end, window, step))
        assert url.path == "/loki/api/v1/query"
        assert parse_qs(url.query)["time"] == [str(end * 10**9)]


@given(end=_ENDS, window=_SECONDS.filter(lambda s: s > 1), data=st.data())
def test_a_shorter_step_reads_the_whole_window_as_a_range(end, window, data):
    step = data.draw(st.integers(min_value=1, max_value=window - 1))
    url = urlsplit(_url(end, window, f"{step}s"))
    assert url.path == "/loki/api/v1/query_range"
    params = parse_qs(url.query)
    assert params["start"] == [str((end - window) * 10**9)]
    assert params["end"] == [str(end * 10**9)]


@given(step=_SECONDS)
def test_a_query_with_no_window_is_judged_against_lokis_default_hour(step):
    assert core.step_covers_window(f"{step}s", None, None) == (step >= 3600)


@given(
    window=st.integers(min_value=1, max_value=43200),
    until=st.integers(min_value=0, max_value=43200),
)
@example(window=1440, until=1440)
def test_a_relative_window_as_long_as_the_step_is_covered(window, until):
    """The edges are subtracted from a fractional clock, so their distance is not exact."""
    start, end = core.since_window_ns(f"{window + until}m", f"{until}m")
    assert core.step_covers_window(f"{window}m", start, end)
