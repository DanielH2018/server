"""The landing's wait on the hosts a merge reaches (H3, *Steps*, H3.9a and H3.9b).

`pipeline.py:_step_ci` calls `host_targets` after master CI, and `_step_hosts` calls
`wait_for_hosts` after the deploy phase. The plan is docs/archive/host/h3-pi-pilot.md; the
contract is C6's *Hosts* bullet in docs/archive/contracts.md.

`host_targets` names the hosts whose package the merge changes. It renders every host package
at the merge commit and at its first parent, each in a snapshot from `tools.gate_snapshot`,
and keeps the hosts whose trees differ. It renders every shared package under
`hosts/packages/` the same way, and a host whose rendered `nfpm.yaml` depends on a shared
package that differs is a target too: the host's updater installs that package. When a
snapshot or a render fails, every host with a `hosts/<host>/package.yml` at the merge commit
is a target, so a failure waits rather than skips. A merge-commit render that fails on a module
the primary's `.venv` lacks, in a merge that changes `uv.lock`, is named as a dependency the
merge adds: the venv gains it when `homelab-checkout-sync` next runs.

`wait_for_hosts` then reads Prometheus until each target settles:

| What it reads | How the landing ends |
|---|---|
| every target's applied SHA is the merge or descends from it, with reconcile at 1 | returns |
| a target's `homelab_host_reconcile_ok` at 0 | `deploy-failed`, exit 1 |
| a target whose compose files change has no passing `homelab_compose_up_result` at that SHA | keeps waiting |
| a target's first-parent package ships no enable link for the updater's timer | `deferred`, exit 75 |
| a target's deadline is more than 45 minutes away | `deferred`, exit 75 |
| a target is still unsettled past its deadline | `deferred`, exit 75 |
| a target it would defer on has no package published at or after the merge, and the builder's reason is not `ok`, `canary` or `no-green` | `unbuilt`, exit 75 |

A target's deadline is the second updater fire after the wait's first query plus 10 minutes,
read from the first parent's rendered schedule. That query follows master CI going green at
the merge, the earliest moment the builder can start on it. The first fire can still precede
the builder's publish. A first
parent that arms daniel-pi's `homelab-updater-poll.timer` adds the poll's fires to the schedule,
because the poll starts the updater once the publish lands.
`host_published.py` decides the `unbuilt` row, which replaces each `deferred` row it covers.

Typical usage example (`pipeline.py`'s, after master CI is green on the merge commit):

    targets = host_targets(ln.opts.primary, merge_sha)
    if targets:
        wait_for_hosts(ln, targets, merge_sha)
"""

import json
import os
import re
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any


from deploy_tools.land_lib.compose_wait import compose_settled, touches_compose
from deploy_tools.land_lib.host_published import unbuilt_hosts
from deploy_tools.land_lib.host_schedule import (
    deadline,
    next_fire,
    utc,
)
from deploy_tools.land_lib.landing import Landing
from deploy_tools.land_lib.outcome import Cause, Verdict, say
from diagnostics.probe_lib.builder import fetch_deadline_s
from lib.progress import OnChange
from deploy_tools.land_lib.tools import gate_snapshot
from lib import snapshot_uv, yaml_fast
from lib.git import git as run_git
from lib.json_types import as_list
from lib.repo_paths import REPO, K8S_ROLES
from lib.systemd_timer import timer_settings

# The renderer's host mode, run from a gate snapshot's root. A daniel-pi render takes about
# 2s; the bound stops a wedged one, which `host_targets` reads as a failed render.
# DECIDED: `sync=False`. Both snapshots share the primary's `.venv`, and `uv.lock` is a
# HOST_INPUTS member, so a synced render would upgrade that venv at the merge commit and
# downgrade it at the first parent while a session or `homelab-checkout-sync` may be using
# it. A render that needs a dependency the venv lacks fails instead, and a failed render
# waits on every host.
RENDERER = "scripts/renderer/homelab_render.py"
HOST_RENDER_TIMEOUT = 300
HostTree = dict[str, tuple[str, int, bytes]]
MISSING_MODULE = re.compile(r"ModuleNotFoundError: No module named '([^'.]+)")

PROMETHEUS_PORT = 9090
LOOPBACK = "127.0.0.1"
# Read the address from role defaults like `observability_loki_ip`, never through `prom_endpoint`,
# which decrypts.
OBSERVABILITY_DEFAULTS = K8S_ROLES / "observability" / "defaults" / "main.yml"
CLUSTER_IP_KEY = "observability_prometheus_cluster_ip"
QUERY_TIMEOUT_S = 10
UNREACHABLE = "Prometheus unreachable on loopback and ClusterIP"

APPLIED = "homelab_host_applied_info"
RECONCILE_OK = "homelab_host_reconcile_ok"
LAST_SUCCESS = "homelab_host_update_success_timestamp_seconds"

UPDATER_TIMER = "homelab-updater.timer"
UNIT_ROOT = PurePosixPath("root/usr/lib/systemd/system")
DROPIN = UNIT_ROOT / f"{UPDATER_TIMER}.d" / "50-homelab.conf"
# daniel-pi's poll (hosts/components/pi-updater-poll/), which starts the updater on a publish.
POLL_TIMER = "homelab-updater-poll.timer"
# The shared timer, copied byte for byte into homelab-updater. A host drop-in overrides it.
SHARED_TIMER = Path("hosts/packages/homelab-updater/units") / UPDATER_TIMER

# DECIDED: the schedule is read in UTC. OnCalendar fires on the host's local clock, and every
# host runs Etc/UTC (`weekly_reboot_timezone` in estate/vars.yml records the same fact for
# the reboot cron).
MAX_WAIT_S = 45 * 60
POLL_S = 30

START_UPDATER = "sudo systemctl start homelab-updater.service"
CLEAR_HOLD = "sudo /usr/lib/homelab/homelab-updater --clear-hold"


@dataclass(frozen=True)
class HostTarget:
    """A host whose package the merge changes, and what its first parent's package arms.

    Attributes:
        host: The inventory host name, as `homelab-updater` labels its series.
        armed: Whether the first parent's package ships the enable link for the updater's
            timer. None when the render that would say failed.
        triggers: The timer's triggers with the host's drop-in applied, as
            `systemd_timer.timer_settings` returns them. None when unknown.
        delay: The timer's `RandomizedDelaySec`, in seconds.
        compose: Whether the merge changes the files the package installs under
            `/usr/lib/homelab/compose/`, so the wait also needs `compose_wait`'s condition.
    """

    host: str
    armed: bool | None = None
    triggers: dict[str, list[str]] | None = None
    delay: int = 0
    compose: bool = False


@dataclass(frozen=True)
class RenderFailed:
    """A render that did not produce a package tree.

    Attributes:
        missing: The top-level module the renderer could not import, from its
            `ModuleNotFoundError`. None when the render failed some other way.
    """

    missing: str | None = None


def render_host_tree(snapshot: Path, host: str) -> HostTree | RenderFailed:
    """`host`'s package as the renderer in `snapshot` renders it, or why the render failed.

    The renderer runs from the snapshot, never imported here, so the inventory, the templates
    and the renderer code are all the snapshot's commit's. `gate_snapshot` points
    `UV_PROJECT_ENVIRONMENT` at the primary's `.venv` for the life of the snapshot.
    """
    return _render_tree(snapshot, ["host", "--host", host], Path("hosts") / host)


def render_package_tree(snapshot: Path, package: str) -> HostTree | RenderFailed:
    """The shared `package` as the renderer in `snapshot` renders it, or why it failed."""
    return _render_tree(
        snapshot, ["package", "--name", package], Path("packages") / package
    )


def _render_tree(
    snapshot: Path, args: list[str], subdir: Path
) -> HostTree | RenderFailed:
    with tempfile.TemporaryDirectory(prefix="land-host-render-") as out:
        try:
            done = subprocess.run(
                snapshot_uv.argv(
                    snapshot, "python", RENDERER, *args, "--out", out, sync=False
                ),
                cwd=snapshot,
                capture_output=True,
                text=True,
                timeout=HOST_RENDER_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            say(f"host render of {subdir} at {snapshot} did not finish: {exc}")
            return RenderFailed()
        if done.returncode != 0:
            last = (done.stderr.strip().splitlines() or ["no output"])[-1]
            say(f"host render of {subdir} at {snapshot} failed: {last}")
            missing = MISSING_MODULE.search(done.stderr)
            return RenderFailed(missing[1] if missing else None)
        return read_host_tree(Path(out) / subdir)


def depends_of(tree: HostTree) -> set[str]:
    """The package names a rendered tree's `nfpm.yaml` depends on, without version bounds."""
    entry = tree.get("nfpm.yaml")
    if entry is None:
        return set()
    spec = yaml_fast.safe_load(entry[2].decode())
    if not isinstance(spec, dict):
        return set()
    return {
        re.split(r"[\s(]", str(dep).strip(), maxsplit=1)[0]
        for dep in as_list(spec.get("depends") or [], "nfpm.yaml depends")
    }


def read_host_tree(root: Path) -> HostTree:
    """The package directory `write_packages` wrote at `root`, keyed by path under it.

    A link is read as a link, never followed: an enable link points at a unit another package
    installs, so it dangles here.
    """
    tree: HostTree = {}
    for path in sorted(root.rglob("*")):
        key = path.relative_to(root).as_posix()
        if path.is_symlink():
            tree[key] = ("link", 0, os.fsencode(os.readlink(path)))
        elif path.is_file():
            tree[key] = ("file", path.stat().st_mode & 0o7777, path.read_bytes())
    return tree


def fetch_url(url: str, timeout: float) -> bytes:
    """The body of an HTTP GET of `url`."""
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.read()


@dataclass(frozen=True)
class HostReads:
    """Every boundary the host wait crosses, so a test replaces one field."""

    snapshot: Callable[[Path, str], AbstractContextManager[Path | None]] = gate_snapshot
    render: Callable[[Path, str], HostTree | RenderFailed] = render_host_tree
    render_package: Callable[[Path, str], HostTree | RenderFailed] = render_package_tree
    git: Callable[..., Any] = run_git
    fetch: Callable[[str, float], bytes] = fetch_url
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    defaults: Path = field(default=OBSERVABILITY_DEFAULTS)


REAL_READS = HostReads()


# -- host_targets ------------------------------------------------------------------------


def host_targets(
    primary: Path, merge: str, reads: HostReads = REAL_READS
) -> list[HostTarget]:
    """The hosts whose package, or a shared package it depends on, differs from the parent's.

    The comparison is between the renders at `merge` and at its first parent. A host with no package at the merge commit is never a target: nothing would apply. A host
    whose package the merge adds is one, with nothing armed at the first parent.
    """
    parent = reads.git("rev-parse", "--verify", f"{merge}^1", cwd=primary, check=False)
    if parent.returncode != 0:
        say(f"host targets: no first parent of {merge[:12]}; waiting on every host")
        return _every_host(primary, merge, reads)
    first_parent = parent.stdout.strip()
    with (
        reads.snapshot(primary, merge) as at_merge,
        reads.snapshot(primary, first_parent) as at_parent,
    ):
        if at_merge is None or at_parent is None:
            say("host targets: a snapshot failed; waiting on every host")
            return _every_host(primary, merge, reads)
        shared = _changed_packages(at_merge, at_parent, reads)
        if shared is None:
            return _every_host(primary, merge, reads)
        before = _hosts_in(at_parent)
        targets = []
        for host in sorted(_hosts_in(at_merge)):
            new = reads.render(at_merge, host)
            old = reads.render(at_parent, host) if host in before else {}
            if isinstance(new, RenderFailed) or isinstance(old, RenderFailed):
                _say_render_failed(host, new, at_merge, at_parent)
                return _every_host(primary, merge, reads)
            if new != old or depends_of(new) & shared:
                target = _target(host, old, at_parent)
                targets.append(replace(target, compose=touches_compose(old, new)))
        return targets


def _hosts_in(root: Path) -> set[str]:
    return {spec.parent.name for spec in (root / "hosts").glob("*/package.yml")}


def _packages_in(root: Path) -> set[str]:
    return {
        spec.parent.name for spec in (root / "hosts/packages").glob("*/package.yml")
    }


def _changed_packages(
    at_merge: Path, at_parent: Path, reads: HostReads
) -> set[str] | None:
    """The shared packages whose render differs between the two snapshots; None on a failure."""
    before = _packages_in(at_parent)
    changed = set()
    for package in sorted(_packages_in(at_merge)):
        new = reads.render_package(at_merge, package)
        old = reads.render_package(at_parent, package) if package in before else {}
        if isinstance(new, RenderFailed) or isinstance(old, RenderFailed):
            _say_render_failed(package, new, at_merge, at_parent)
            return None
        if new != old:
            changed.add(package)
    return changed


def _say_render_failed(
    name: str, new: HostTree | RenderFailed, at_merge: Path, at_parent: Path
) -> None:
    """Say that a render of `name` failed, naming a missing module the merge's uv.lock adds."""
    lock = Path("uv.lock")
    if (
        isinstance(new, RenderFailed)
        and new.missing
        and (at_merge / lock).read_bytes() != (at_parent / lock).read_bytes()
    ):
        say(
            f"host targets: the render of {name} failed because the primary .venv lacks "
            f"{new.missing!r}, a dependency this merge adds to uv.lock; the venv gains it "
            "when homelab-checkout-sync next runs, so this landing waits on every host once"
        )
    else:
        say(f"host targets: the render of {name} failed; waiting on every host")


def _every_host(primary: Path, merge: str, reads: HostReads) -> list[HostTarget]:
    """Every host with a `hosts/<host>/package.yml` at `merge`, each with its schedule unknown."""
    listing = reads.git(
        "ls-tree", "--name-only", merge, "hosts/", cwd=primary, check=False
    )
    if listing.returncode == 0:
        names = [PurePosixPath(p).name for p in listing.stdout.split()]
        hosts = {
            name
            for name in names
            if reads.git(
                "cat-file",
                "-e",
                f"{merge}:hosts/{name}/package.yml",
                cwd=primary,
                check=False,
            ).returncode
            == 0
        }
    else:
        # The merge commit cannot be read, so this checkout's own tree is the nearest answer.
        hosts = _hosts_in(REPO)
    return [HostTarget(host) for host in sorted(hosts)]


def _target(host: str, old: HostTree, at_parent: Path) -> HostTarget:
    """`host` as a target, armed and scheduled the way its first-parent package is.

    DECIDED: both the enable link and the schedule come from the first parent's render, never
    the merge commit's (H3.9a item 5). Before the builder publishes this merge, a host holds at
    best the first parent's package, so a link or a drop-in that arrives in this merge changes
    nothing until an updater run installs it.
    """
    armed = _links(old, UPDATER_TIMER)
    shared = at_parent / SHARED_TIMER
    if not old or not shared.is_file():
        return HostTarget(host, armed=armed)
    dropin = old.get(str(DROPIN))
    dropins = [dropin[2].decode()] if dropin else []
    poll = old.get(str(UNIT_ROOT / POLL_TIMER))
    try:
        triggers, delay = timer_settings(shared.read_text(), dropins)
        if poll and _links(old, POLL_TIMER):
            polls, poll_delay = timer_settings(poll[2].decode(), [])
            for key, values in polls.items():
                triggers.setdefault(key, []).extend(values)
            delay = max(delay, poll_delay)
    except ValueError:
        return HostTarget(host, armed=armed)
    return HostTarget(host, armed=armed, triggers=triggers, delay=delay)


def _links(tree: HostTree, unit: str) -> bool:
    """Whether `tree` ships an enable link for `unit` in some `.wants` directory."""
    return any(
        kind == "link"
        and PurePosixPath(key).name == unit
        and PurePosixPath(key).parent.name.endswith(".wants")
        for key, (kind, _, _) in tree.items()
    )


# -- the schedule ------------------------------------------------------------------------


# -- the transport -----------------------------------------------------------------------


class PrometheusUnreachable(Exception):
    """Neither the loopback port nor the ClusterIP answered a query."""


def prometheus_cluster_ip(defaults: Path = OBSERVABILITY_DEFAULTS) -> str | None:
    """Prometheus's ClusterIP from observability's role defaults, or None when absent."""
    try:
        lines = defaults.read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        if line.startswith(f"{CLUSTER_IP_KEY}:"):
            return line.split(":", 1)[1].strip() or None
    return None


def _refused_or_timed_out(exc: OSError) -> bool:
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    return isinstance(reason, (ConnectionRefusedError, TimeoutError, socket.timeout))


def query(promql: str, reads: HostReads) -> list[dict]:
    """The instant-vector result of `promql`: loopback first, then the ClusterIP.

    The ClusterIP is asked only when the loopback port refuses or times out.

    Raises:
        PrometheusUnreachable: Both refused or timed out, or the ClusterIP is not pinned.
        OSError: The answering Prometheus failed some other way.
        ValueError: The answer is not a Prometheus success.
    """
    params = urllib.parse.urlencode({"query": promql})
    cluster_ip = prometheus_cluster_ip(reads.defaults)
    for address in (LOOPBACK, cluster_ip):
        if address is None:
            continue
        url = f"http://{address}:{PROMETHEUS_PORT}/api/v1/query?{params}"
        try:
            body = reads.fetch(url, QUERY_TIMEOUT_S)
        except OSError as exc:
            if _refused_or_timed_out(exc):
                continue
            raise
        answer = json.loads(body)
        if not isinstance(answer, dict) or answer.get("status") != "success":
            raise ValueError(f"Prometheus did not answer {promql!r} with success")
        return answer["data"]["result"]
    raise PrometheusUnreachable(UNREACHABLE)


# -- the settle rule ---------------------------------------------------------------------


@dataclass
class HostState:
    """What Prometheus reports for one host.

    Attributes:
        applied: The `sha` label of each `homelab_host_applied_info` series, 12 hex digits.
        reconcile_ok: `homelab_host_reconcile_ok`, or None when the series is absent.
        last_success: `homelab_host_update_success_timestamp_seconds`, or None when absent.
    """

    applied: list[str] = field(default_factory=list)
    reconcile_ok: float | None = None
    last_success: float | None = None


def read_states(hosts: list[str], reads: HostReads) -> dict[str, HostState]:
    """Each host's state, from three queries. A host Prometheus reports nothing for is absent."""
    selector = '{host=~"%s"}' % "|".join(hosts)
    states: dict[str, HostState] = {}
    for sample in query(APPLIED + selector, reads):
        labels = sample["metric"]
        states.setdefault(labels["host"], HostState()).applied.append(
            labels.get("sha", "")
        )
    for sample in query(RECONCILE_OK + selector, reads):
        state = states.setdefault(sample["metric"]["host"], HostState())
        state.reconcile_ok = float(sample["value"][1])
    for sample in query(LAST_SUCCESS + selector, reads):
        state = states.setdefault(sample["metric"]["host"], HostState())
        state.last_success = float(sample["value"][1])
    return states


_APPLIED_SHA = re.compile(r"[0-9a-f]{7,40}")


def covers(applied: str, merge: str, primary: Path, reads: HostReads) -> bool:
    """Whether the applied commit `applied`, a SHA prefix, is `merge` or descends from it.

    A commit the primary checkout does not know is not a descendant: the host is not settled.
    """
    # The label comes from a host's textfile exporter, so it is checked before it reaches git argv.
    if not _APPLIED_SHA.fullmatch(applied):
        return False
    if merge.startswith(applied):
        return True
    return (
        reads.git(
            "merge-base", "--is-ancestor", merge, applied, cwd=primary, check=False
        ).returncode
        == 0
    )


def settled(
    state: HostState | None, merge: str, primary: Path, reads: HostReads
) -> bool:
    """Whether a host has applied `merge` or a descendant, with reconcile at 1.

    An absent series is not settled.
    """
    if state is None or state.reconcile_ok != 1:
        return False
    return any(covers(sha, merge, primary, reads) for sha in state.applied)


# -- wait_for_hosts ----------------------------------------------------------------------


def wait_for_hosts(
    ln: Landing,
    targets: list[HostTarget],
    merge: str,
    reads: HostReads = REAL_READS,
) -> None:
    """Return once every target has settled on `merge`; otherwise end the landing.

    It queries once before anything else, so a target that already settled never waits. The
    deadline counts updater fires after that first query. The caller runs this only once
    master CI is green at `merge`.

    Args:
        ln: The landing, which `finish` ends.
        targets: What `host_targets` returned.
        merge: The merge commit's full SHA.
        reads: The boundaries.

    Raises:
        Outcome: Through `ln.finish`: `deploy-failed` for a held host, and `deferred` for a
            target the landing cannot wait for, or one still unsettled past its deadline.
            `unbuilt` replaces `deferred` when the builder has published no package at or
            after the merge for a host it names.
    """
    primary = ln.opts.primary
    head = f"PR #{ln.opts.pr}, {merge[:12]}"
    pending = list(targets)
    deadlines: dict[str, float] = {}
    green_at: float | None = None
    progress = OnChange(say)
    while True:
        states = _poll(pending, reads)
        if states is not None:
            held = [
                t.host
                for t in pending
                if (states.get(t.host) or HostState()).reconcile_ok == 0
            ]
            if held:
                ln.ledger.cause = Cause.RECONCILE_HELD
                ln.finish(
                    Verdict.DEPLOY_FAILED,
                    1,
                    f"{head} — reconcile failed on {', '.join(held)}, which holds every "
                    f"update. Fix the cause, then run `{CLEAR_HOLD}` on each held host",
                )
            pending = [
                t
                for t in pending
                if not (
                    settled(states.get(t.host), merge, primary, reads)
                    and _compose_ok(t, merge, primary, reads)
                )
            ]
        ln.transitions.progress(
            len(targets) - len(pending), len(targets), "hosts applied"
        )
        if not pending:
            say(f"hosts applied: {', '.join(t.host for t in targets)}")
            return
        now = reads.clock()
        if green_at is None:
            green_at = now
            unwaitable = _unwaitable(pending, green_at, deadlines)
            if unwaitable:
                _defer(
                    ln, head, unwaitable, merge, green_at, reads, Cause.UPDATER_NOT_DUE
                )
        late = [t for t in pending if now > deadlines[t.host]]
        if late:
            _defer(
                ln, head, _late(late, states, deadlines), merge, green_at, reads, None
            )
        progress(f"waiting for hosts to apply: {', '.join(t.host for t in pending)}")
        reads.sleep(POLL_S)


def _compose_ok(t: HostTarget, merge: str, primary: Path, reads: HostReads) -> bool:
    """True for a target without the compose condition; else whether its last run passed."""
    if not t.compose:
        return True
    try:
        return compose_settled(t.host, merge, primary, reads, covers, query)
    except PrometheusUnreachable, OSError, ValueError, KeyError, IndexError, TypeError:
        say(f"{t.host}: the compose result could not be read; not settled")
        return False


def _poll(pending: list[HostTarget], reads: HostReads) -> dict[str, HostState] | None:
    """The pending hosts' states, or None, printing why, when Prometheus did not answer."""
    try:
        return read_states([t.host for t in pending], reads)
    except PrometheusUnreachable as exc:
        say(f"{exc}; not settled")
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        say(f"Prometheus query failed ({exc}); not settled")
    return None


def _defer(
    ln: Landing,
    head: str,
    reasons: dict[str, str],
    merge: str,
    green_at: float,
    reads: HostReads,
    cause: Cause | None,
) -> None:
    """End the landing on `reasons`, keyed by host: `unbuilt` if the builder never got there.

    The builder is asked only here, never on a poll: before a deferral, a missing publish is
    the builder still working. A failing reason from a fetch before `green_at`, the wait's
    first query, may predate the merge's fix, so this waits for the builder's next run, up to
    `probe.py builder`'s fetch deadline. Past it, the reason stands. `cause` rides beside
    `deferred` only, never beside `unbuilt`.
    """
    hosts, primary = list(reasons), ln.opts.primary
    unbuilt = unbuilt_hosts(hosts, merge, primary, reads, covers, query, green_at)
    while unbuilt is None:
        if reads.clock() > green_at + fetch_deadline_s():
            unbuilt = unbuilt_hosts(hosts, merge, primary, reads, covers, query)
            break
        say(
            "the builder has not fetched master since CI went green; waiting for its run"
        )
        reads.sleep(POLL_S)
        unbuilt = unbuilt_hosts(hosts, merge, primary, reads, covers, query, green_at)
    if unbuilt:
        ln.finish(Verdict.UNBUILT, 75, f"{head} — {'; '.join(unbuilt)}")
    if cause:
        ln.ledger.cause = cause
    ln.finish(Verdict.DEFERRED, 75, f"{head} — {'; '.join(reasons.values())}")


def _unwaitable(
    pending: list[HostTarget],
    green_at: float,
    deadlines: dict[str, float],
) -> dict[str, str]:
    """Why each target no wait can see settle cannot be waited for; fills `deadlines`.

    DECIDED: a target whose schedule is unknown, because its render failed or its timer is
    one this cannot read, waits the full 45 minutes rather than being refused, so a failure
    waits rather than skips (H3.9a item 2).

    DECIDED: the deadline counts fires after `green_at`, never after the merge. No host can
    apply a merge before master CI is green at it, and host-package CI runs about 34 minutes,
    longer than a merge-anchored deadline. Anchored on the merge, 24 of 51 host deferrals in
    the 14 days to 2026-11-09 had passed their deadline before CI went green, and every host
    in the 45 never re-run applied the merge later, at a median of 15 minutes.
    """
    reasons = {}
    for target in pending:
        if target.armed is False:
            reasons[target.host] = (
                f"{target.host}'s package at the first parent ships no enable link for "
                f"{UPDATER_TIMER}, so no timer is armed. Start the updater on "
                f"{target.host}: `{START_UPDATER}`"
            )
            continue
        due = deadline(target, green_at)
        deadlines[target.host] = green_at + MAX_WAIT_S if due is None else due
        if due is not None and due - green_at > MAX_WAIT_S:
            fire = next_fire(target, green_at)
            when = utc(fire) if fire is not None else "an unknown time"
            reasons[target.host] = (
                f"{target.host}'s next updater fire is at {when}, and its deadline "
                f"{utc(due)} is more than {MAX_WAIT_S // 60} minutes away. To apply "
                f"sooner, start the updater on {target.host}: `{START_UPDATER}`"
            )
    return reasons


def _late(
    late: list[HostTarget],
    states: dict[str, HostState] | None,
    deadlines: dict[str, float],
) -> dict[str, str]:
    parts = {}
    for target in late:
        state = (states or {}).get(target.host) or HostState()
        success = (
            f"its last update success was at {utc(state.last_success)}"
            if state.last_success is not None
            else f"it reports no {LAST_SUCCESS}"
        )
        parts[target.host] = (
            f"{target.host} has not applied it by {utc(deadlines[target.host])}; {success}"
        )
    return parts
