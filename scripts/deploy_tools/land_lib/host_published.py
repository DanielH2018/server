"""Whether the builder has published a host's package at the merge commit or after it.

`host_wait.wait_for_hosts` asks before it ends a landing `deferred` on a host's updater. An
updater fire installs only what the builder has published, so a deferral on a host whose
package was never built at the merge names a fire that cannot apply it. During the builder
outage of 2026-11-02, five landings read `deferred` that way and hid the outage.

It also names the trial host when a failed reconcile there holds the builder's rollout gate.

It reads the series `probe.py builder` reads from daniel-box's textfiles, through the
Prometheus query the host wait already uses:

- `homelab_repo_published_info{package,sha,version}`: each version the repository serves;
- `homelab_builder_unbuilt_since_timestamp_seconds{reason,sha}`: the builder's reason, and
  under reason `canary` the trial host as `host`;
- `homelab_builder_fetch_timestamp_seconds`: when the builder last fetched master. A reason
  from a run that fetched before the landing saw master CI green at the merge may describe an
  ancestor the merge fixes, so it is not trusted until a later run replaces it.

Typical usage example (`host_wait.py`'s, before it ends a landing `deferred`):

    hosts = {"daniel-pi0": frozenset({"homelab-daniel-pi0"})}
    unbuilt = unbuilt_hosts(hosts, merge, primary, reads, covers, query, green_at)
"""

from collections.abc import Callable
from pathlib import Path

from deploy_tools.land_lib.host_prometheus import PrometheusUnreachable
from deploy_tools.land_lib.outcome import say
from diagnostics.probe_lib.builder import HEALTHY

PUBLISHED = "homelab_repo_published_info"
UNBUILT_SINCE = "homelab_builder_unbuilt_since_timestamp_seconds"
FETCHED = "homelab_builder_fetch_timestamp_seconds"
RECONCILE_OK = "homelab_host_reconcile_ok"
# `no-green` is included: the host wait runs only once master CI is green, so the builder has not
# run since.
LAGGING = HEALTHY | {"no-green"}
# What a query that gives no usable answer raises.
UNREADABLE = (
    PrometheusUnreachable,
    OSError,
    ValueError,
    KeyError,
    IndexError,
    TypeError,
)


def package_of(host: str) -> str:
    """The host package's name, as `renderer_lib/host.py` names it."""
    return f"homelab-{host}"


def failed_trial[Reads](
    reads: Reads, query: Callable[[str, Reads], list[dict]]
) -> str | None:
    """Why the builder publishes no other host's package, when its trial host failed.

    While the builder's rollout gate is open its reason is `canary`, and the series names the
    trial host and the commit on trial. A trial host at `homelab_host_reconcile_ok` 0 does not
    close the gate, so every other host's package waits behind it.

    Args:
        reads: `host_wait.HostReads`, passed through to `query`.
        query: `host_prometheus.query`.

    Returns:
        One sentence naming the trial host and the commit, or None when no gate is open, the
        trial host reconciles, or a series cannot be read.
    """
    try:
        builder = query(UNBUILT_SINCE, reads)
        gate = builder[0]["metric"] if builder else {}
        if gate.get("reason") != "canary":
            return None
        host, sha = gate["host"], gate["sha"]
        rows = query(f'{RECONCILE_OK}{{host="{host}"}}', reads)
        if not rows or float(rows[0]["value"][1]) != 0:
            return None
    except UNREADABLE as exc:
        say(f"the builder's rollout gate could not be read ({exc})")
        return None
    return (
        f"{host} reports a failed reconcile while the builder holds the other hosts' "
        f"packages for it at {sha}, so none is published until {host} reconciles"
    )


def unbuilt_hosts[Reads](
    hosts: dict[str, frozenset[str]],
    merge: str,
    primary: Path,
    reads: Reads,
    covers: Callable[[str, str, Path, Reads], bool],
    query: Callable[[str, Reads], list[dict]],
    fetched_after: float | None = None,
) -> list[str] | None:
    """One sentence for each package of `hosts` the builder has not published at `merge`.

    A host counts only while the builder's reason is outside `LAGGING`.

    DECIDED: an `ok`, `canary` or `no-green` builder that has not reached the merge is lagging
    by design, because its timer, its canary gate or its read of the green CI is still to come.
    Any other reason means no build is coming.

    Args:
        hosts: Each host the landing would defer on, mapped to the packages whose publish at
            `merge` an updater run there applies: its own package, or the shared packages
            the merge reaches it through (`host_wait.HostTarget.packages`).
        merge: The merge commit's full SHA.
        primary: The checkout `covers` asks git in.
        reads: `host_wait.HostReads`, passed through to `covers` and `query`.
        covers: `host_wait.covers`.
        query: `host_prometheus.query`.
        fetched_after: When the landing saw master CI green at the merge. A failing reason
            counts only from a builder that fetched after it; None trusts any reason.

    Returns:
        An empty list when every such package is published at or after `merge`, when the
        builder is healthy, or when a series cannot be read: an unread source proves nothing.
        None when the reason is failing but the builder last fetched before `fetched_after`.
    """
    try:
        published = [s["metric"] for s in query(PUBLISHED, reads)]
        builder = [s["metric"] for s in query(UNBUILT_SINCE, reads)]
        fetched = [float(s["value"][1]) for s in query(FETCHED, reads)]
    except UNREADABLE as exc:
        say(f"the builder's published versions could not be read ({exc}); deferring")
        return []
    if not builder:
        say(f"Prometheus reports no {UNBUILT_SINCE}; deferring")
        return []
    reason = builder[0].get("reason", "?")
    if reason in LAGGING:
        return []
    if fetched_after is not None and fetched and max(fetched) < fetched_after:
        return None
    sentences = []
    for host, packages in hosts.items():
        for package in sorted(packages):
            rows = [labels for labels in published if labels.get("package") == package]
            if not rows:
                say(
                    f"Prometheus reports no {PUBLISHED} for {package}; deferring {host}"
                )
                continue
            if any(covers(r.get("sha", ""), merge, primary, reads) for r in rows):
                continue
            versions = ", ".join(sorted(r.get("version", "?") for r in rows))
            sentences.append(
                f"the builder has published no {package} at or after {merge[:12]}, so no "
                f"updater fire on {host} can apply it: the builder's reason is `{reason}`, "
                f"and the last {package} it published is {versions}. Read "
                "`uv run python scripts/diagnostics/probe.py builder`, fix the builder, then "
                "re-run land.sh"
            )
    return sentences
