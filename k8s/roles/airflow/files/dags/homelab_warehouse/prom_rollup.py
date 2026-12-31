"""Read one UTC day of Prometheus series, and summarise each series for that day.

Every rollup that loads from Prometheus reads through this module. A range query runs at a
one-minute step, so a missing step is a gap of at least a minute, and `max_gap_s` is the
longest run of missing steps.

Stdlib only, so the repo's tests import it without Airflow.

Typical usage example:

    window = held_window(day)
    stats = day_stats(fetch_range(PROM_URL, query, window)[0], window)
"""

import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from .warehouse import DayNotHeld

PROM_URL = "http://prometheus.observability.svc.cluster.local:9090"
STEP_S = 60

# Prometheus' size cap can bind before its time cap, so the oldest held day is read, not assumed.
OLDEST_SAMPLE_QUERY = "prometheus_tsdb_lowest_timestamp_seconds"

# The hosts every day must carry a row for.
EXPECTED_HOSTS = frozenset({"daniel-box", "daniel-server"})

# kube-router admits a new pod's traffic a few seconds after start, so a task pod's first call
# retries.
CONNECT_ATTEMPTS = 6
CONNECT_BACKOFF_S = 5.0


@dataclass(frozen=True)
class DayWindow:
    """One UTC day, as the step timestamps a range query returns for it.

    Attributes:
      day: The day.
      start: Unix seconds of the day's first step, 00:00.
      end: Unix seconds of the day's last step, 23:59.
    """

    day: date
    start: int
    end: int

    @classmethod
    def for_day(cls, day: date) -> "DayWindow":
        start = int(
            datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()
        )
        return cls(day, start, start + 86400 - STEP_S)

    @property
    def steps(self) -> int:
        return (self.end - self.start) // STEP_S + 1


def in_backfill_window(day: date, now: datetime, oldest_sample: datetime) -> bool:
    """Whether `day` is complete and Prometheus still holds all of it.

    Args:
      day: The day a run would load.
      now: The current time.
      oldest_sample: The time of Prometheus' oldest stored sample. A day starting before it is
        already partly dropped, and loading it would fail the quality check on a gap.
    """
    day_start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return oldest_sample <= day_start and day_start + timedelta(days=1) <= now


def oldest_sample(
    base_url: str,
    opener: Callable = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
) -> datetime:
    """The time of Prometheus' oldest stored sample.

    Raises:
      RuntimeError: Prometheus did not answer with exactly one sample.
    """
    result = fetch_instant(base_url, OLDEST_SAMPLE_QUERY, opener, sleep)
    if len(result) != 1:
        raise RuntimeError(
            f"{OLDEST_SAMPLE_QUERY} returned {len(result)} series, not 1"
        )
    return datetime.fromtimestamp(float(result[0]["value"][1]), timezone.utc)


def fetch_instant(
    base_url: str,
    query: str,
    opener: Callable = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict]:
    """Run a Prometheus instant query and return its `result` list, retried as `fetch_range`."""
    params = urllib.parse.urlencode({"query": query})
    return get_json(f"{base_url}/api/v1/query?{params}", opener, sleep)["result"]


def read_json(
    request: str | urllib.request.Request,
    opener: Callable = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
    timeout: float = 60,
):
    """GET a URL or request from a source by ClusterIP and return its parsed JSON body.

    Retries a refused or unreachable connection `CONNECT_ATTEMPTS` times, because kube-router
    admits a new pod a few seconds late. An HTTP error is not retried: the request, not the
    network, is wrong.

    Raises:
      urllib.error.URLError: The connection failed on every attempt.
    """
    for attempt in range(CONNECT_ATTEMPTS):
        try:
            with opener(request, timeout=timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError:
            raise
        except urllib.error.URLError:
            if attempt == CONNECT_ATTEMPTS - 1:
                raise
            sleep(CONNECT_BACKOFF_S * (attempt + 1))
    raise AssertionError("unreachable")


def get_json(
    url: str,
    opener: Callable = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """GET a Prometheus API URL through `read_json` and return its `data`.

    Raises:
      RuntimeError: The API answered with a status other than `success`.
      urllib.error.URLError: The connection failed on every attempt.
    """
    body = read_json(url, opener, sleep)
    if body.get("status") != "success":
        raise RuntimeError(f"refused {url}: {body.get('error', body)}")
    return body["data"]


def held_window(
    day: date,
    baseline: timedelta = timedelta(0),
    opener: Callable = urllib.request.urlopen,
) -> DayWindow:
    """`day`'s window, once Prometheus wholly holds the day and the `baseline` before it.

    Raises:
      DayNotHeld: The day has not ended, or Prometheus dropped part of it or of its baseline.
    """
    window = DayWindow.for_day(day)
    oldest = oldest_sample(PROM_URL, opener)
    if not in_backfill_window(day, datetime.now(timezone.utc), oldest + baseline):
        needed = datetime.fromtimestamp(window.start, timezone.utc) - baseline
        raise DayNotHeld(
            f"Prometheus holds samples from {oldest}, and the load reads from {needed} "
            "to the end of the day"
        )
    return window


def fetch_range(
    base_url: str,
    query: str,
    window: DayWindow,
    opener: Callable = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
    step_s: int = STEP_S,
    through_midnight: bool = False,
) -> list[dict]:
    """Run a Prometheus range query over `window` and return its `result` list.

    Retries a refused or unreachable connection `CONNECT_ATTEMPTS` times. An HTTP error or a
    non-success body is not retried: the query, not the network, is wrong.

    Args:
      step_s: The query's step.
      through_midnight: End at the next day's 00:00 rather than the day's last minute, for a
        counter whose value at the day's end is what a row needs.

    Raises:
      RuntimeError: Prometheus answered with a non-success status.
      urllib.error.URLError: The connection failed on every attempt.
    """
    end = window.start + 86400 if through_midnight else window.end
    params = urllib.parse.urlencode(
        {"query": query, "start": window.start, "end": end, "step": step_s}
    )
    return get_json(f"{base_url}/api/v1/query_range?{params}", opener, sleep)["result"]


def series_identity(series: Mapping) -> frozenset:
    """A result series' full label set, as a key that matches it across queries."""
    return frozenset(series["metric"].items())


def baselines_by_series(result: list[dict]) -> dict[frozenset, float]:
    """An instant query's result as each series' value, keyed by `series_identity`."""
    return {series_identity(series): float(series["value"][1]) for series in result}


def series_increase(series: Mapping, baseline: float) -> float:
    """A counter series' rise over a range result from `baseline`, counting a reset from zero."""
    previous = baseline
    rise = 0.0
    for _, value in sorted((int(float(t)), float(v)) for t, v in series["values"]):
        rise += value - previous if value >= previous else value
        previous = value
    return rise


def max_gap_s(timestamps: Iterable[int], window: DayWindow) -> int:
    """The longest run of missing steps in `window`, in seconds; the whole day when empty."""
    present = sorted(t for t in timestamps if window.start <= t <= window.end)
    if not present:
        return window.steps * STEP_S
    edges = [window.start - STEP_S, *present, window.end + STEP_S]
    return max(b - a - STEP_S for a, b in zip(edges, edges[1:], strict=False))


def percentile(values: list[float], q: float) -> float:
    """The `q` quantile of `values` by linear interpolation, as PromQL's quantile computes it."""
    ordered = sorted(values)
    rank = q * (len(ordered) - 1)
    low = math.floor(rank)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


@dataclass(frozen=True)
class DayStats:
    """One series' summary over one day, from the steps the range query returned."""

    min: float
    avg: float
    max: float
    p95: float
    samples: int
    max_gap_s: int


def window_points(series: Mapping, window: DayWindow) -> dict[int, float]:
    """One range-query series' values inside `window`, by their step's timestamp."""
    return {
        int(float(ts)): float(value)
        for ts, value in series["values"]
        if window.start <= int(float(ts)) <= window.end
    }


def day_stats(series: Mapping, window: DayWindow) -> DayStats | None:
    """The day's summary of one range-query series; None when it has no sample in `window`."""
    points = window_points(series, window)
    if not points:
        return None
    values = list(points.values())
    return DayStats(
        min=min(values),
        avg=round(sum(values) / len(values), 3),
        max=max(values),
        p95=round(percentile(values, 0.95), 3),
        samples=len(values),
        max_gap_s=max_gap_s(points, window),
    )
