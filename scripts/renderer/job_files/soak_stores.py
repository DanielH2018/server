"""When source-controller first stored an OCIRepository's artifact, by records a restart keeps.

A source-controller restart re-stamps the artifact's `lastUpdateTime`, so `flux_soak.bound_t0`
dates T0 from these records instead whenever one holds R's first store. `flux_soak.py` imports
it, and the soak ConfigMap carries it beside that script.
"""

from collections.abc import Iterable, Mapping
from math import inf

from soak_reads import parse_time

# source-controller's annotation naming the artifact revision a `NewArtifact` Event stored.
EVENT_REVISION_KEY = "source.toolkit.fluxcd.io/revision"
FLUX_NAMESPACE = "flux-system"


def stores(name: str) -> str:
    """kube-state-metrics' series for the OCIRepository `name`, one per revision it reported."""
    return (
        'gotk_resource_info{customresource_kind="OCIRepository",'
        f'exported_namespace="{FLUX_NAMESPACE}",name="{name}"}}'
    )


def first_store(events: Iterable[Mapping], revision: str) -> float | None:
    """When source-controller first stored `revision`, by `homelab`'s `NewArtifact` `events`.

    None when no Event names `revision` after the last store of another revision: an Event
    expires after an hour, and a re-store of the same revision folds into the older Event.
    """
    stores = [
        (
            (e["metadata"].get("annotations") or {}).get(EVENT_REVISION_KEY),
            parse_time(e["firstTimestamp"]),
            parse_time(e["lastTimestamp"]),
        )
        for e in events
    ]
    since = max((last for named, _, last in stores if named != revision), default=-inf)
    found = [first for named, first, _ in stores if named == revision and first > since]
    return min(found, default=None)


def stored_after(result: list, revision: str, gap: float) -> float | None:
    """The last time kube-state-metrics reported another revision before its run of `revision`.

    `result` is `stores` over a range. The answer precedes `revision`'s first store,
    which happened between that report and the next one. None when no other revision's report
    precedes the run, since the range may then have cut the run's start; when the latest report
    names another revision; or when the run's first report follows that report by more than
    `gap` seconds, since an outage between them would date the store too early. A series with
    no `revision` label reports no artifact.
    """
    reports = sorted(
        (float(at), series["metric"]["revision"])
        for series in result
        if "revision" in series["metric"]
        for at, _ in series.get("values") or []
    )
    since = max((at for at, named in reports if named != revision), default=inf)
    first = min(
        (at for at, named in reports if named == revision and at > since), default=inf
    )
    return since if first - since <= gap else None
