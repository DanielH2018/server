"""The alert-plane half of `probe.py health <tag>`: firing alerts and ingress probes.

`run_health` calls `gate` after the rollout rollup passes. The selector is
C7's *Health gate* in docs/archive/contracts.md, with its six departures from the
literal `ALERTS{alertstate="firing",service="<tag>"}`. D5's soak reads the same set, so a
change to `gated_selectors` is a contract change, not a local tweak.

Two halves, each judged against a reference time:

  - Alerts. A firing alert in the gated set fails the gate only when it became active
    (`ALERTS_FOR_STATE`) after the tag's reference time: the time its Kustomization first
    reported its current revision. With no reference time every gated
    alert fails. Older alerts, and firing alerts
    outside the gated set, print as notes.
  - Probes. The newest `probe_success{service="<tag>"}` sample of each target must postdate
    the rollout, and read 1. A tag whose entry renders no ingress route skips this half, and
    so does a route Prometheus has not loaded a probe target for yet (`unprobed_route`).

A would-fail result is re-read once after `REREAD_WAIT_S`, because a probe alert that fired
during a slow rollout can still read firing at the first read. Every wait ends inside
`PROCESS_DEADLINE`, so a plumbing check's settle wait shortens the probe polls rather than
pushing the process past `detach_notify.PROBE_TIMEOUT_S`. A re-read that cannot fit raises
`observability.Unreadable`, because the would-fail read it was meant to confirm stays unconfirmed.

Every read goes through Prometheus' query-only IngressRoute, which admits `/api/v1/query`
alone. A read that fails raises `observability.Unreadable` (exit 75), never a pass. One read goes to
Alertmanager instead, because `ALERTS` shows no silence or inhibition: `alertmanager_api` names
the one muting a gated alert, and its failure prints a note rather than changing the verdict.
"""

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple

# `probe_lib` is a namespace package under `scripts/`, as in health.py.


from diagnostics.probe_lib import alertmanager_api, core
from lib import failing_inputs, observability
from diagnostics.probe_lib.health_rollout import Pod
from lib.obs_api import prom_query_url
from lib.json_types import JsonObject, JsonValue, as_list, as_object, as_object_list
from lib.k8s_conditions import ConditionStatus

type SeriesKey = frozenset[tuple[str, str]]
type Query = Callable[[str], list[JsonObject]]


def series_labels(series: JsonObject) -> dict[str, str]:
    """The `metric` labels of an instant-query or range-query series."""
    metric = as_object(series.get("metric") or {}, "series metric")
    return {k: str(v) for k, v in metric.items()}


def to_float(value: JsonValue) -> float:
    """`value` as a float, or `ValueError` when it is not a number or a numeric string."""
    if isinstance(value, str | int | float):
        return float(value)
    raise ValueError(f"expected a number, got {type(value).__name__}")


def sample_raw(series: JsonObject) -> str:
    """The value half of an instant-query series' `[timestamp, value]` pair.

    Prometheus encodes a sample's value as a string, so `NaN` and `+Inf` survive JSON.

    Raises:
        ValueError: the value is not a string.
    """
    value = as_list(series["value"], "series value")[1]
    if not isinstance(value, str):
        raise ValueError(f"expected a sample string, got {type(value).__name__}")
    return value


def sample_value(series: JsonObject) -> float:
    """The value of an instant-query series, as a float."""
    return to_float(sample_raw(series))


def note_selector(tag: str) -> str:
    """Every firing alert of `tag` the gate may name, gated or only noted."""
    return (
        f'ALERTS{{alertstate="firing",service="{tag}",shadow!="true",'
        'alertname!="Watchdog"}'
    )


def gated_selectors(tag: str) -> tuple[str, str]:
    """The two selectors whose union is C7's gated set for `tag`."""
    base = note_selector(tag)[:-1]
    return (base + ',severity="critical"}', base + ',verify="true"}')


# An alert already firing at Prometheus start reads an activation within one evaluation, which this
# covers with room for a slow start.
RESTART_SLACK_S = 120

# One 1m scrape interval plus slack, the plan's bound on waiting for a fresh probe sample.
PROBE_WAIT_S = 90
POLL_S = 10
REREAD_WAIT_S = 60

# Prometheus retains about a week, so an older revision reads as first reported at the window start,
# which gates more alerts, never fewer.
FLUX_LOOKBACK = "7d"


# The query door's Traefik `rate-limit` is 300/min per client, shared by every gate on a host.
RATE_LIMITED = 429
RETRY_DELAYS_S = (2, 4, 8, 16)
# Restates `detach_notify.PROBE_TIMEOUT_S` (probe_lib may not import deploy_tools): its expiry
# grades a tag unhealthy, so every wait ends before it.
PROBE_TIMEOUT_S = 300
# Room after the last wait for the reads that follow it and the process exit.
READ_MARGIN_S = 15
# A 429 retry sleeps only while every wait that can still follow it fits after it.
RETRY_CUTOFF_S = (
    PROBE_TIMEOUT_S - (PROBE_WAIT_S + REREAD_WAIT_S + PROBE_WAIT_S) - READ_MARGIN_S
)


class RetryWindow:
    """The span from a probe process's start in which a sleep may still end.

    Attributes:
        cutoff_s: the seconds after `start` by which a sleep must end.
        clock: a monotonic clock in seconds.
        start: the clock reading the span opens at.
    """

    def __init__(
        self,
        cutoff_s: float,
        clock: Callable[[], float] = time.monotonic,
        start: float | None = None,
    ) -> None:
        self.cutoff_s = cutoff_s
        self.clock = clock
        self.start = clock() if start is None else start

    def allows(self, delay: float) -> bool:
        """True when a sleep of `delay` seconds from now ends inside the window."""
        return self.clock() - self.start + delay <= self.cutoff_s

    def remaining(self) -> float:
        """The seconds left before the window closes, never below 0."""
        return max(0.0, self.cutoff_s - (self.clock() - self.start))


PROCESS_WINDOW = RetryWindow(RETRY_CUTOFF_S)
PROCESS_DEADLINE = RetryWindow(PROBE_TIMEOUT_S - READ_MARGIN_S)


def _get_json(
    url: str,
    resolve: str | None,
    get: Callable[..., tuple[int, str]],
    sleep: Callable[[float], None],
    window: RetryWindow,
) -> JsonValue:
    """The parsed body of a GET on `url`, re-sent after a 429 while `window` allows.

    Raises:
        observability.Unreadable: curl failed.
        observability.NonJsonResponse: the body is not JSON, a 429 that outlasted the retries included.
    """
    status, body = get(url, resolve=resolve)
    for delay in RETRY_DELAYS_S:
        if status != RATE_LIMITED or not window.allows(delay):
            break
        sleep(delay)
        status, body = get(url, resolve=resolve)
    if status == 0:
        raise observability.Unreadable(f"curl {url} failed: {body}")
    return observability.parse_json(url, body)


def prom_query(
    promql: str,
    endpoint: Callable[[], tuple[str, str | None]] | None = None,
    fetch: Callable[..., JsonValue] | None = None,
    get: Callable[..., tuple[int, str]] | None = None,
    sleep: Callable[[float], None] | None = None,
    window: RetryWindow | None = None,
) -> list[JsonObject]:
    """The `result` list of one instant query.

    Args:
        promql: the instant query.
        endpoint: returns `(base_url, resolve_pin)`; defaults to `observability.prom_endpoint`.
        fetch: returns the parsed body of `(url, resolve=)`. When given, it replaces the
            status-aware read and its 429 retry.
        get: returns `(http_status, body)` for `(url, resolve=)`, status 0 for a failed curl;
            defaults to `core.get_status`.
        sleep: the backoff sleep; defaults to `time.sleep`.
        window: the `RetryWindow` a backoff sleep must end inside; defaults to
            `PROCESS_WINDOW`.

    Raises:
        observability.Unreadable: curl failed, the edge kept answering 429, or Prometheus did not
            answer `success`.
    """
    base, pin = (endpoint or observability.prom_endpoint)()
    url = prom_query_url(base, promql)
    if fetch is not None:
        data = fetch(url, resolve=pin)
    else:
        data = _get_json(
            url,
            pin,
            get or core.get_status,
            sleep or time.sleep,
            window or PROCESS_WINDOW,
        )
    if not isinstance(data, dict) or data.get("status") != "success":
        raise observability.Unreadable(
            f"Prometheus refused {promql}: {str(data)[:300]}"
        )
    payload = as_object(data.get("data") or {}, "Prometheus data")
    return as_object_list(payload.get("result") or [], "Prometheus result")


@dataclass(frozen=True)
class PromTools:
    """The boundaries `gate` crosses, so a test replaces a field rather than patching.

    `silences` reads Alertmanager's alerts for a tag. None skips that read, so a test that
    builds its own tools never reaches the network; `DEFAULT_PROM` sets the real one.
    `deadline` is the window every wait of `gate` must end inside. None bounds nothing;
    `DEFAULT_PROM` sets `PROCESS_DEADLINE`.
    """

    query: Query = prom_query
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.time
    silences: Callable[[str], list[JsonValue]] | None = None
    deadline: RetryWindow | None = None


DEFAULT_PROM = PromTools(
    silences=alertmanager_api.service_alerts, deadline=PROCESS_DEADLINE
)


def _bounded(wait_s: float, tools: PromTools) -> float:
    """`wait_s`, cut to what is left of `tools.deadline`."""
    if tools.deadline is None:
        return wait_s
    return min(wait_s, tools.deadline.remaining())


def _labels(
    series: JsonObject, drop: tuple[str, ...] = ("__name__",)
) -> dict[str, str]:
    return {k: v for k, v in series_labels(series).items() if k not in drop}


def _key(series: JsonObject) -> SeriesKey:
    # ALERTS_FOR_STATE carries every label ALERTS does except `alertstate`.
    return frozenset(_labels(series, ("__name__", "alertstate")).items())


def _name(series: JsonObject) -> str:
    labels = _labels(series)
    return f"{labels.get('alertname', '?')}{{severity={labels.get('severity', '?')}}}"


# The rules that cover every listed host check, so their name alone does not say what failed.
CHECK_RULES = frozenset({"CheckFailed", "CheckNotReporting"})


def alert_subject(labels: Mapping[str, object]) -> str:
    """The alert's name, as `<name>/<check>` for a rule that covers every host check. Pure."""
    name = str(labels.get("alertname", "?"))
    check = labels.get("check")
    return f"{name}/{check}" if name in CHECK_RULES and check else name


def _when(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


CONTENT_LABEL = "content_digest"


def flux_reference(tag: str, query: Query) -> float | None:
    """When `tag`'s Kustomization first reported its current content, or None with no series.

    It is the time after which a firing alert of `tag` counts against this deploy (C7). With
    None, every gated alert fails.

    `gotk_resource_info` (C6) is one series per label set, so the earliest sample agreeing
    with the newest one on `content_digest` is the first report of the content now applied.
    A newest sample without the label, from a bundle or a kube-state-metrics older than it,
    falls back to `revision`: matching on an absent label would match every sample in the
    lookback.

    DECIDED: the earliest agreeing sample, not the start of the newest run — a revert to
    content seen earlier in the lookback reads back to that first report. That moves the
    reference earlier, which gates more alerts, never fewer, and keeps one instant query.
    Root `homelab` stamps the annotation and `<tag>` applies the content, unordered, so the
    reference can trail the content by one root apply plus one scrape.
    """
    selector = f'gotk_resource_info{{customresource_kind="Kustomization",name="{tag}"}}'
    newest = query(selector)
    if not newest:
        return None
    on = CONTENT_LABEL if _labels(newest[0]).get(CONTENT_LABEL) else "revision"
    rows = query(
        f"min(min_over_time(timestamp({selector})[{FLUX_LOOKBACK}:1m]) "
        f"and on({on}) {selector})"
    )
    return sample_value(rows[0]) if rows else None


class Failing(NamedTuple):
    """One reason the alert plane fails a tag.

    Attributes:
        line: what the gate prints.
        input: the alert's name, or the `instance` of a probe that reads 0. "" for a failure
            that is no reading, such as a probe with no fresh sample, so that no PR's
            `Intended-Outage:` line can cover it.
    """

    line: str
    input: str = ""


def judge_alerts(
    tag: str, reference: float | None, query: Query
) -> tuple[list[Failing], list[str]]:
    """(failures, note lines) for the firing alerts of `tag` against `reference`."""
    gated: dict[SeriesKey, JsonObject] = {}
    for selector in gated_selectors(tag):
        for series in query(selector):
            gated[_key(series)] = series
    activations = {
        _key(s): sample_value(s) for s in query(f'ALERTS_FOR_STATE{{service="{tag}"}}')
    }
    since = "no reference time" if reference is None else f"after {_when(reference)}"
    failing, notes = (
        [],
        [f"  alerts: {len(gated)} gated alert(s) firing, judged {since}"],
    )
    prom_start = None
    for key, series in sorted(gated.items(), key=lambda kv: _name(kv[1])):
        active = activations.get(key)
        if reference is not None and active is not None and active <= reference:
            notes.append(
                f"  note: {_name(series)} firing since {_when(active)}, before the "
                f"reference {_when(reference)}"
            )
            continue
        alertname = _labels(series).get("alertname", "")
        if active is None:
            line = f"  {_name(series)} firing, activation time unreadable"
            failing.append(Failing(line, alertname))
            continue
        if prom_start is None:
            rows = query('process_start_time_seconds{job="prometheus"}')
            prom_start = sample_value(rows[0]) if rows else float("nan")
        if active <= prom_start + RESTART_SLACK_S:
            line = (
                f"  {_name(series)} firing, active since Prometheus started at "
                f"{_when(prom_start)}, so its age is unknown"
            )
        else:
            line = f"  {_name(series)} firing since {_when(active)}"
        failing.append(Failing(line, alertname))
    for series in query(note_selector(tag)):
        if _key(series) not in gated:
            notes.append(f"  note: {_name(series)} firing, outside the gated set")
    return failing, notes


PROBE_JOB = "blackbox-ingress"


def unprobed_route(tag: str, query: Query) -> tuple[list[Failing], list[str]]:
    """(failures, note lines) for a routed `tag` with no `probe_success` series.

    The blackbox job's static labels reach its `up` series, so `up{service="<tag>"}` exists
    exactly when Prometheus has loaded the tag's target. With the target loaded, no probe
    series means the probe stopped reporting (blackbox-exporter down reads `up` 0), which
    fails. With the job loaded and the target absent, Flux has not applied the `observability`
    render that carries the route yet, so a new service's first gate would otherwise fail a
    healthy rollout. That passes with a note. With no `up` series for the job at all, the job is broken, which fails.

    `/api/v1/targets` would answer the same question, but Prometheus' IngressRoute admits
    `/api/v1/query` alone.
    """
    if query(f'up{{job="{PROBE_JOB}",service="{tag}"}}'):
        return [
            Failing(
                f"  {tag}'s probe target is loaded but reported no probe_success series "
                f"within {PROBE_WAIT_S}s"
            )
        ], []
    if not query(f'up{{job="{PROBE_JOB}"}}'):
        return [
            Failing(
                f"  the {PROBE_JOB} job has no targets loaded, so {tag}'s route is unprobed"
            )
        ], []
    return [], [
        f"  note: {tag} has an ingress route that Prometheus does not probe yet; Flux loads "
        f"its {PROBE_JOB} target when it applies `observability`, so re-run this gate then"
    ]


def judge_probes(
    tag: str, reference: float, tools: PromTools
) -> tuple[list[Failing], list[str]]:
    """(failures, note lines) for `tag`'s ingress probes, waiting for a fresh sample.

    `reference` is when the rollout completed. A sample at or before it may be the old pod's
    1 or a mid-rollout 0, so it decides nothing.
    """
    selector = f'probe_success{{service="{tag}"}}'
    deadline = tools.clock() + _bounded(PROBE_WAIT_S, tools)
    while True:
        values = {_key(s): s for s in tools.query(selector)}
        if not values:
            if tools.clock() >= deadline:
                return unprobed_route(tag, tools.query)
            tools.sleep(min(POLL_S, deadline - tools.clock()))
            continue
        stamps = {
            _key(s): sample_value(s) for s in tools.query(f"timestamp({selector})")
        }
        stale = [k for k in values if stamps.get(k, 0.0) <= reference]
        if not stale:
            break
        if tools.clock() >= deadline:
            return [
                Failing(
                    f"  probe {dict(k).get('instance', '?')} reported no sample after "
                    f"{_when(reference)} within {PROBE_WAIT_S}s"
                )
                for k in stale
            ], []
        tools.sleep(min(POLL_S, deadline - tools.clock()))
    failing, notes = [], []
    for k, s in values.items():
        line = (
            f"  probe {dict(k).get('instance', '?')} reads probe_success "
            f"{sample_raw(s)} at {_when(stamps[k])}"
        )
        value = sample_value(s)
        if value == 1:
            notes.append(line)
        else:
            failing.append(
                Failing(line, dict(k).get("instance", "") if value == 0 else "")
            )
    return failing, notes


def gate(
    tag: str,
    reference: float | None,
    probe_reference: float,
    has_route: bool,
    tools: PromTools = DEFAULT_PROM,
) -> tuple[int, list[str]]:
    """(exit code, lines) for the alert plane of `tag`.

    When it fails and every failure has a name, the last line is their `PROBE-FAILING:` line
    (`lib.failing_inputs`).

    Args:
        tag: The deploy tag, which is every rule's and probe target's `service` label.
        reference: The alert reference time in epoch seconds, or None when the tag has none.
        probe_reference: When the rollout completed, in epoch seconds.
        has_route: Whether the tag's rendered entry has an ingress route.
        tools: The Prometheus read, sleep and clock, and the Alertmanager read that names a
            gated alert's silence or inhibition without changing the exit code.

    Raises:
        observability.Unreadable: a Prometheus read failed, or the re-read of a would-fail result
            would not end inside `tools.deadline`.
    """

    def judge() -> tuple[list[Failing], list[str]]:
        failing, notes = judge_alerts(tag, reference, tools.query)
        if has_route:
            probe_failing, probe_notes = judge_probes(tag, probe_reference, tools)
        else:
            probe_failing = []
            probe_notes = [
                f"  note: {tag} renders no ingress route, probe half skipped"
            ]
        return failing + probe_failing, notes + probe_notes

    failing, notes = judge()
    if failing:
        if _bounded(REREAD_WAIT_S, tools) < REREAD_WAIT_S:
            raise observability.Unreadable(
                f"{tag}: no time left for the {REREAD_WAIT_S}s re-read inside the "
                f"{PROBE_TIMEOUT_S}s probe timeout, so this read stays unconfirmed:"
                f"{failing[0].line}"
            )
        tools.sleep(REREAD_WAIT_S)
        failing, notes = judge()
    if tools.silences is not None:
        notes += alertmanager_api.gate_notes(tag, tools.silences)
    lines = [f.line for f in failing] + notes
    if failing and all(f.input for f in failing):
        lines.append(failing_inputs.render(f.input for f in failing))
    return (1 if failing else 0), lines


def epoch(stamp: str | None) -> int | None:
    """An RFC3339 `...Z` timestamp as epoch seconds, or None when it does not parse."""
    try:
        when = datetime.fromisoformat(stamp or "")
    except ValueError, TypeError:
        return None
    return int(when.timestamp()) if when.tzinfo else None


def pods_ready_at(pods: Iterable[Pod]) -> int | None:
    """The newest Ready transition across `pods`, in epoch seconds, or None."""
    times = [
        epoch(pod.ready.last_transition)
        for pod in pods
        if pod.ready is not None and pod.ready.status is ConditionStatus.TRUE
    ]
    times = [t for t in times if t is not None]
    return max(times) if times else None


def has_ingress_route(entry: JsonObject | None) -> bool:
    """Whether `entry` renders an ingress probe target, as prometheus.yml.j2 does.

    The blackbox job loops over `containers_list | ingress_probe_targets`, so the same filter
    applied to this one entry is the render. An entry whose route was removed keeps an old
    `probe_success` series inside the lookback, which must not read as a stopped probe.
    """
    if entry is None:
        return False
    from renderer.template_filters.ingress_probes import ingress_probe_targets

    return bool(ingress_probe_targets([entry]))


def check(
    tag: str,
    ready_at: float | None,
    entry: JsonObject | None,
    tools: PromTools = DEFAULT_PROM,
) -> tuple[int, list[str]]:
    """`gate` for `tag`, with both reference times derived from its Kustomization and rollout.

    The probe reference is the later of the alert reference and the newest pod Ready
    transition: a sample before it may be the old pod's 1 or a mid-rollout 0.
    """
    reference = flux_reference(tag, tools.query)
    rolled = [t for t in (reference, ready_at) if t is not None]
    probe_reference = max(rolled) if rolled else tools.clock()
    return gate(tag, reference, probe_reference, has_ingress_route(entry), tools)
