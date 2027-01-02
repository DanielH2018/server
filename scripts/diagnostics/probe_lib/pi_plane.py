"""`probe.py targets [--pi]` — scrape targets, and daniel-pi0's own.

Plain `targets` prints each down target and the up count; `targets --json` prints the
Prometheus answer itself. daniel-pi0 runs no kubelet, so `--pi` scopes the view
to the jobs observability's prometheus.yml.j2 declares on it.

`alerts --pi` filters in probe_lib/alerts.py, beside the series it reads, and takes its job
set from `declared_pi_job_names` here.
"""

import argparse
import json
import re
from collections.abc import Iterable, Sequence
from collections.abc import Set as AbstractSet

from diagnostics.probe_lib.cli_parser import Subcommand, exits, flag

# Use `core.<name>` for anything tests monkeypatch: a `from core import` binds a snapshot the patch
# never reaches.
from diagnostics.probe_lib import core
from lib import observability
from lib.inventory_lists import PI_HOST
from lib.observability import prom_endpoint
from lib.obs_api import prom_targets_url

from lib.exit_codes import PROBE_UNREADABLE
from lib.json_types import JsonObject, as_object_list, object_or_empty
from lib.repo_paths import REPO

PROMETHEUS_TEMPLATE_PATH = (
    REPO / "k8s/roles/observability/templates/config/prometheus.yml.j2"
)

# prometheus.yml.j2 writes `origin: daniel-pi0` literally, so the label equals the host name by
# convention only.
PI_ORIGIN_LABEL = PI_HOST

_JOB_NAME_RE = re.compile(r"^\s*-\s*job_name:\s*(\S+)")


def declared_pi_job_names(text: str) -> set[str]:
    """Prometheus job names whose static target is daniel-pi0's LAN IP.

    Parses observability's prometheus.yml.j2 rather than hand-listing "node-pi": a
    job renamed or added there is picked up with no change to this file. `k8s_pi_client_ip`
    is the only thing in the template that names daniel-pi0 — the Pi runs no kubelet, so it
    can never appear via the pod-discovery jobs, only via a STATIC target (see the "daniel-pi0,
    the one host outside the cluster" comment in the template itself).
    """
    names: set[str] = set()
    pending: str | None = None
    for line in text.splitlines():
        m = _JOB_NAME_RE.match(line)
        if m:
            pending = m.group(1)
            continue
        if "k8s_pi_client_ip" in line and pending:
            names.add(pending)
    return names


def format_pi_targets(
    declared: AbstractSet[str], active_targets: Iterable[JsonObject]
) -> tuple[str, int]:
    """Summarize daniel-pi0's Prometheus scrape targets. Pure. Returns (text, exit_code).

    `declared` is the job-name set from declared_pi_job_names(); `active_targets` is
    Prometheus's own `data.activeTargets` list. A declared job absent from the live set is
    reported MISSING and fails the gate — dividing the Pi's own live set by itself would read
    a scrape config with a silently dropped job as 100% healthy.
    """
    live = {
        str(t.get("scrapePool")): t
        for t in active_targets
        if object_or_empty(t.get("labels")).get("origin") == PI_ORIGIN_LABEL
        or object_or_empty(t.get("labels")).get("instance") == PI_ORIGIN_LABEL
    }
    missing = sorted(declared - live.keys())
    orphans = sorted(live.keys() - declared)
    lines = []
    for name in sorted(declared):
        target = live.get(name)
        if target is None:
            lines.append(
                f"  {name}: MISSING — declared in prometheus.yml.j2, not scraping"
            )
            continue
        health = target.get("health", "unknown")
        if health == "up":
            lines.append(f"  {name}: up")
        else:
            err = target.get("lastError") or "no error given"
            lines.append(f"  {name}: {health} — {err}")
    for name in orphans:
        lines.append(
            f"  {name}: live, not declared (job renamed in prometheus.yml.j2?)"
        )
    down = [
        name for name, t in live.items() if name in declared and t.get("health") != "up"
    ]
    up = len(declared) - len(missing) - len(down)
    head = f"{up}/{len(declared)} {PI_HOST} targets up"
    text = "\n".join([head, *lines])
    return text, 1 if missing or down else 0


def format_targets(active: Sequence[JsonObject]) -> tuple[str, int]:
    """(text, exit code) for every scrape target: the count, then one line per down target."""
    down = [t for t in active if t.get("health") != "up"]
    lines = [f"{len(active) - len(down)}/{len(active)} targets up"]
    for t in down:
        labels = object_or_empty(t.get("labels"))
        job, inst = labels.get("job", "?"), labels.get("instance", "?")
        err = " ".join(str(t.get("lastError") or "no error given").split())[:120]
        lines.append(f"  ✗ {job} [{inst}] {err}")
    return "\n".join(lines), 1 if down else 0


def run_targets(
    ns: argparse.Namespace,
    client: observability.Client = observability.CLIENT,
) -> int:
    """`probe.py targets` (exit 0 = every target is up); `--pi` scopes it to daniel-pi0.

    Raises:
        observability.Unreadable: Prometheus listed no target. It always scrapes some, so an
            empty list is no reading.
    """
    if ns.pi:
        return run_pi_targets(ns, client)
    base, pin = prom_endpoint()
    url = prom_targets_url(base)
    if ns.dry_run:
        return core.print_dry_run(url, resolve=pin)
    data, err = client.json_object(url, resolve=pin)
    if data is None:
        return err or PROBE_UNREADABLE
    if ns.json:
        print(json.dumps(data))
        return 0
    active = as_object_list(
        object_or_empty(data.get("data")).get("activeTargets"), "activeTargets"
    )
    if not active:
        raise observability.Unreadable("Prometheus listed no active scrape target")
    text, code = format_targets(active)
    print(text)
    return code


def run_pi_targets(
    ns: argparse.Namespace, client: observability.Client = observability.CLIENT
) -> int:
    """`probe.py targets --pi` (exit 0 = every declared Pi job is up)."""
    base, pin = prom_endpoint()
    url = prom_targets_url(base)
    if ns.dry_run:
        return core.print_dry_run(url, resolve=pin)
    declared = declared_pi_job_names(PROMETHEUS_TEMPLATE_PATH.read_text())
    data, err = client.json_object(url, resolve=pin)
    if data is None:
        return err or PROBE_UNREADABLE
    active = as_object_list(
        object_or_empty(data.get("data")).get("activeTargets"), "activeTargets"
    )
    text, code = format_pi_targets(declared, active)
    print(text)
    return code


def _targets_arguments(parser: argparse.ArgumentParser) -> None:
    flag(
        parser, "--json", "print the raw /api/v1/targets JSON instead, with no verdict"
    )
    flag(
        parser,
        "--pi",
        "scope to daniel-pi0's own scrape jobs (derived from the k8s_pi_client_ip static "
        "targets in observability's prometheus.yml.j2), formatted rather than raw JSON, and "
        "judged: "
        + exits(
            "every declared job is up", "a declared job is down or has gone missing"
        ),
    )


TARGETS = Subcommand(
    name="targets",
    summary="Prometheus scrape-target health: down targets and the up count (--pi scopes to "
    "daniel-pi0, --json prints the raw API response)",
    help="Prometheus scrape-target health: each down target, then the up count",
    arguments=_targets_arguments,
    run=run_targets,
    exits=(
        "every target is up",
        "a target is down",
    ),
)
