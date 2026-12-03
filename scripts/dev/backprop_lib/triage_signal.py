"""The triage signal: alerts whose falls the triage poller keeps finding no route for.

The poller on daniel-box counts each fall of an alert that `poll_routes` has no key for in
`homelab_triage_unrouted_falls_total{alertname, service}`, and node_exporter publishes it. This
reads the counter's increase over the window from Prometheus, so it needs no access to the
poller's state directory and still counts once the poller is armed. A fall routed to `none`, or
held back because its service is on the restart allowlist, is a decision and is never counted.

`increase()` reads a series that first appears at 1 as no increase, so the first fall of a new
alert in the window is not counted; FALL_BUDGET allows for that.
"""

from datetime import UTC, datetime

from dev.backprop_lib import register
from dev.backprop_lib.register import Budget, Gap, Outcome
from diagnostics.probe_lib import core
from lib.json_types import as_object, as_object_list, object_or_empty

WINDOW_DAYS = 7
# Counted unrouted falls of one alert and service in WINDOW_DAYS before it is a gap.
FALL_BUDGET = 3
METRIC = "homelab_triage_unrouted_falls_total"
QUERY = f"sum by (alertname, service) (increase({METRIC}[{WINDOW_DAYS}d]))"
PINS = "hosts/components/claude-code/templates/claude-triage-pins.j2"
TITLE_SUFFIX = " keeps falling with no triage route"
WHAT = "alert(s) falling with no triage route past their weekly budget, last 7d"


class Unreadable(Exception):
    """Prometheus could not be read, or answered without a result."""


def find_gaps(
    falls: dict[tuple[str, str], int], now: float, cite: str | None = None
) -> list[Gap]:
    """The alerts whose unrouted falls reached FALL_BUDGET, most falls first. Pure.

    Args:
        falls: counted unrouted falls in the window per (alertname, service).
        now: epoch seconds the window ends.
        cite: the `path:line` of the route table, or None.
    """
    until = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M")
    gaps = []
    for (alertname, service), n in falls.items():
        if n < FALL_BUDGET:
            continue
        scope = service or "no service"
        detail = (
            f"`{alertname}` (`service={service}`) fell {n} times in the {WINDOW_DAYS} days to "
            f"{until} UTC, and the triage poller found no `poll_routes` key for it each time, "
            f"so no triage run opened. Its budget is {FALL_BUDGET}.\n\n"
            f"Route it to a profile, or to `none` if no run should open, in `poll_routes`"
            f"{f' at `{cite}`' if cite else ''}. To see the count, query `{METRIC}` in Prometheus."
        )
        gaps.append(
            Gap(
                name=alertname,
                scope=scope,
                suffix=TITLE_SUFFIX,
                starts=(now,) * n,
                budget=FALL_BUDGET,
                severity="low",
                detail=detail,
                cite=cite,
                verify=f"`backprop.py triage` no longer lists {scope}/{alertname}",
            )
        )
    gaps.sort(key=lambda g: (-g.count, g.name, g.scope))
    return gaps


def read_falls() -> dict[tuple[str, str], int]:
    """The window's counted unrouted falls from Prometheus, per (alertname, service)."""
    base, pin = core.prom_endpoint()
    try:
        data = as_object(
            core.fetch_parsed(core.prom_query_url(base, QUERY), resolve=pin),
            "unrouted falls response",
        )
    except core.Unreadable as e:
        raise Unreadable("unrouted falls unread") from e
    if data.get("status") != "success":
        raise Unreadable(f"unrouted falls unread: status {data.get('status')!r}")
    falls = {}
    for series in as_object_list(
        object_or_empty(data.get("data")).get("result"), "unrouted falls result"
    ):
        labels = object_or_empty(series.get("metric"))
        value = series.get("value")
        if not isinstance(value, list) or len(value) != 2:
            raise Unreadable(f"unrouted falls unread: sample {value!r}")
        key = (str(labels.get("alertname", "")), str(labels.get("service", "")))
        falls[key] = round(float(str(value[1])))
    return falls


def routes_cite() -> str | None:
    lines = (register.REPO / PINS).read_text().splitlines()
    return next(
        (f"{PINS}:{i}" for i, line in enumerate(lines, 1) if "set poll_routes" in line),
        None,
    )


def run(budget: Budget, now: float) -> Outcome:
    """Settle the window's alerts that keep falling with no triage route."""
    return register.settle(
        "triage", find_gaps(read_falls(), now, routes_cite()), budget
    )
