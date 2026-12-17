"""The triage signal: alerts whose falls the triage poller keeps finding no route for.

The poller on daniel-box counts each fall of an alert that `poll_routes` has no key for in
`homelab_triage_unrouted_falls_total{alertname, service}`, and node_exporter publishes it. This
reads the counter over the window from Prometheus as a range query, so it needs no access to the
poller's state directory and still counts once the poller is armed. A fall routed to `none`, or
held back because its service is on the restart allowlist, is a decision and is never counted.

Each fall is stamped with the step its counter rose in, so a fix closed mid-window is judged only
on the falls after it. The first sample of a series in the window is its baseline, so a series
that first appears in the window loses its first fall; FALL_BUDGET allows for that.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from itertools import pairwise

from dev.backprop_lib import register
from dev.backprop_lib.register import Budget, Gap, Outcome
from diagnostics.probe_lib import alerts as alert_history
from lib import observability
from lib.json_types import as_object, as_object_list, object_or_empty

WINDOW_DAYS = 7
# Counted unrouted falls of one alert and service in WINDOW_DAYS before it is a gap.
FALL_BUDGET = 3
METRIC = "homelab_triage_unrouted_falls_total"
QUERY = f"sum by (alertname, service) ({METRIC})"
PINS = "hosts/components/claude-code/templates/claude-triage-pins.j2"
WHAT = "alert(s) falling with no triage route past their weekly budget, last 7d"


class Unreadable(Exception):
    """Prometheus could not be read, or answered without a result."""


def fall_times(samples: Sequence[tuple[float, float]]) -> tuple[float, ...]:
    """One timestamp per fall the counter's samples rose by, newest first. Pure.

    A rise between two samples is stamped at the later one. A drop is a counter reset, so the
    new value is all falls since it. The first sample is the baseline and adds nothing.
    """
    times: list[float] = []
    for (_, before), (t, after) in pairwise(samples):
        times += [t] * round(after - before if after >= before else after)
    return tuple(sorted(times, reverse=True))


def find_gaps(
    falls: dict[tuple[str, str], tuple[float, ...]],
    now: float,
    cite: str | None = None,
) -> list[Gap]:
    """The alerts whose unrouted falls reached FALL_BUDGET, most falls first. Pure.

    Args:
        falls: each unrouted fall's epoch seconds in the window, newest first, per
            (alertname, service).
        now: epoch seconds the window ends.
        cite: the `path:line` of the route table, or None.
    """
    until = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M")
    gaps = []
    for (alertname, service), starts in falls.items():
        if len(starts) < FALL_BUDGET:
            continue
        scope = service or "no service"
        shown = ", ".join(
            datetime.fromtimestamp(s, UTC).strftime("%m-%d %H:%M") for s in starts[:10]
        )
        more = f" and {len(starts) - 10} more" if len(starts) > 10 else ""
        detail = (
            f"`{alertname}` (`service={service}`) fell {len(starts)} times in the "
            f"{WINDOW_DAYS} days to {until} UTC, and the triage poller found no `poll_routes` "
            f"key for it each time, so no triage run opened. Its budget is {FALL_BUDGET}.\n\n"
            f"Falls (UTC): {shown}{more}.\n\n"
            f"Route it to a profile, or to `none` if no run should open, in `poll_routes`"
            f"{f' at `{cite}`' if cite else ''}. To see the count, query `{METRIC}` in Prometheus."
        )
        gaps.append(
            Gap(
                name=alertname,
                scope=scope,
                suffix=register.TITLE_SUFFIXES["triage"],
                starts=starts,
                budget=FALL_BUDGET,
                severity="low",
                detail=detail,
                cite=cite,
                verify=f"`backprop.py triage` no longer lists {scope}/{alertname}",
            )
        )
    gaps.sort(key=lambda g: (-g.count, g.name, g.scope))
    return gaps


def read_falls(now: float) -> dict[tuple[str, str], tuple[float, ...]]:
    """The window's unrouted falls from Prometheus, per (alertname, service)."""
    base, pin = observability.prom_endpoint()
    url = alert_history.range_url(base, WINDOW_DAYS, now, QUERY)
    try:
        data = as_object(
            observability.CLIENT.parsed(url, resolve=pin), "unrouted falls response"
        )
    except observability.Unreadable as e:
        raise Unreadable("unrouted falls unread") from e
    if data.get("status") != "success":
        raise Unreadable(f"unrouted falls unread: status {data.get('status')!r}")
    falls = {}
    for series in as_object_list(
        object_or_empty(data.get("data")).get("result"), "unrouted falls result"
    ):
        labels = object_or_empty(series.get("metric"))
        key = (str(labels.get("alertname", "")), str(labels.get("service", "")))
        falls[key] = fall_times(_samples(series.get("values")))
    return falls


def _samples(values: object) -> list[tuple[float, float]]:
    """A range result's `[[time, "value"], ...]` as (time, value) pairs."""
    if not isinstance(values, list):
        raise Unreadable(f"unrouted falls unread: values {values!r}")
    samples = []
    for pair in values:
        if not (isinstance(pair, list) and len(pair) == 2):
            raise Unreadable(f"unrouted falls unread: sample {pair!r}")
        t, v = pair
        try:
            samples.append((float(str(t)), float(str(v))))
        except ValueError as e:
            raise Unreadable(f"unrouted falls unread: {e}") from e
    return samples


def routes_cite() -> str | None:
    lines = (register.REPO / PINS).read_text().splitlines()
    return next(
        (f"{PINS}:{i}" for i, line in enumerate(lines, 1) if "set poll_routes" in line),
        None,
    )


def run(budget: Budget, now: float) -> Outcome:
    """Settle the window's alerts that keep falling with no triage route."""
    return register.settle(
        "triage", find_gaps(read_falls(now), now, routes_cite()), budget
    )
