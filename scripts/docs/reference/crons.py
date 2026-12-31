#!/usr/bin/env python3
"""Generate docs/reference/crons.md — the jobs that run on a schedule, on the hosts and in the cluster.

WHY THIS PAGE IS WORTH HAVING. The timers are spread across the host packages and the cluster's
jobs across the k8s roles, so no single file answers what a job is and when it runs.

TWO SOURCES. The timer rows come from the rendered host packages
(`docs.catalog_lib.package_timers`), so they show what each host receives, and each job's text
is its service unit's `Description=`. The cluster rows are each CronJob and Longhorn
RecurringJob a role's builder writes, read from its stub-mode render.

Usage::

    uv run python scripts/docs/reference/crons.py --out docs/reference/crons.md
"""

import re
from collections.abc import Sequence
from pathlib import Path

from lib.cli_help import ArgumentParser

from docs.catalog_lib.package_timers import package_timers
from docs.catalog_lib.route_facts import built_manifest_texts
from docs.reader_text import plain
from lib.docs_provenance import md_cell

from lib.repo_paths import BUILDER_FILE, K8S_ROLES, REPO, builder_files

HOSTS = REPO / "hosts"

# The kinds that run on a schedule in the cluster. Longhorn's RecurringJob becomes a CronJob too.
_CLUSTER_KINDS = ("CronJob", "RecurringJob")


def cadence_minutes(schedule: str) -> float | None:
    """The mean interval between runs of a five-field `schedule` that runs at fixed hours daily.

    Returns None for any other shape.
    """
    fields = schedule.split()
    if len(fields) != 5 or fields[2:] != ["*"] * 3:
        return None
    hours = fields[1].split(",")
    if not all(part.isdigit() for part in (fields[0], *hours)):
        return None
    return 1440.0 / len(hours)


def build_timer_rows(hosts_root: Path = HOSTS) -> list[dict[str, str]]:
    """One row per timer the host packages ship, hosts that agree on it sharing the row.

    Args:
        hosts_root: The `hosts/` tree to render.

    Returns:
        One dict per timer and schedule, keyed by the columns rendered in `render_markdown`.
    """
    grouped: dict[tuple[str, ...], list[str]] = {}
    for timer in package_timers(hosts_root):
        schedule = ", ".join(
            f"{key}={value}"
            for key, values in timer.triggers.items()
            for value in values
        )
        user = re.search(r"^User=(.+)$", timer.service, re.M)
        description = re.search(r"^Description=(.+)$", timer.service, re.M)
        key = (
            timer.unit,
            schedule,
            user.group(1) if user else "root",
            description.group(1) if description else "—",
            timer.source,
        )
        host = timer.host if timer.enabled else f"{timer.host} (no enable link)"
        grouped.setdefault(key, []).append(host)
    return [
        {
            "name": unit,
            "schedule": schedule,
            "host": ", ".join(hosts),
            "user": user,
            "description": description,
            "source": source,
        }
        for (unit, schedule, user, description, source), hosts in grouped.items()
    ]


def build_cluster_rows(k8s_roles: Path = K8S_ROLES) -> list[dict[str, str]]:
    """One row per CronJob and Longhorn RecurringJob the builder roles write.

    Only a builder whose source spells one of the two kinds is rendered.

    Args:
        k8s_roles: Root directory of the k8s roles.
    """
    from renderer.renderer_lib.documents import parse_documents

    rows = []
    for builder in sorted(k8s_roles.glob(f"*/{BUILDER_FILE}")):
        sources = [path.read_text() for path in builder_files(builder.parent)]
        if not any(kind in text for text in sources for kind in _CLUSTER_KINDS):
            continue
        for obj, doc in parse_documents(built_manifest_texts(builder.parent)):
            if obj.kind not in _CLUSTER_KINDS:
                continue
            spec = doc["spec"]
            if obj.kind == "CronJob":
                schedule, kind = str(spec["schedule"]), "CronJob"
            else:
                schedule, kind = str(spec["cron"]), f"Longhorn `{spec['task']}`"
            zone = str(spec.get("timeZone", "Etc/UTC"))
            rows.append(
                {
                    "name": obj.name,
                    "schedule": schedule,
                    "zone": "" if zone == "Etc/UTC" else zone,
                    "namespace": str(doc["metadata"]["namespace"]),
                    "kind": kind,
                    "source": f"k8s/roles/{builder.parent.name}/{BUILDER_FILE}",
                }
            )
    return rows


def render_markdown(
    rows: list[dict[str, str]], cluster: Sequence[dict[str, str]] = ()
) -> str:
    """Render the "Scheduled jobs" reference page: the hosts' timers, then the cluster's jobs.

    Args:
        rows: Timer rows as returned by `build_timer_rows`.
        cluster: Cluster job rows as returned by `build_cluster_rows`.

    Returns:
        The full page as Markdown text, ending in a single trailing newline.
    """
    from lib.docs_provenance import generated_banner

    parts = [generated_banner("scripts/docs/reference/crons.py")]
    parts.append("# Scheduled Jobs\n")
    parts.append(
        f"{len(rows)} job(s) scheduled by the host packages' timers, and {len(cluster)} "
        "in the cluster.\n"
    )

    parts.append("## Host timers\n")
    parts.append("| Job | Schedule | Host | User | What it does | Defined in |")
    parts.append("|---|---|---|---|---|---|")
    for row in sorted(rows, key=lambda r: r["name"]):
        # A description is unit text: a bare `*` in it would read as emphasis.
        description = plain(row["description"]).replace("*", "\\*")
        parts.append(
            f"| {md_cell(row['name'])} | `{row['schedule']}` | {md_cell(row['host'])} | "
            f"`{row['user']}` | {md_cell(description)} | `{row['source']}` |"
        )
    parts.append(
        "\nA timer's schedule shows its triggers as systemd reads them, each host's drop-ins "
        "applied. A host marked `(no enable link)` receives the unit and does not arm it.\n"
    )

    parts.append("## Cluster jobs\n")
    parts.append("| Job | Schedule | Namespace | Kind | Defined in |")
    parts.append("|---|---|---|---|---|")
    for row in sorted(cluster, key=lambda r: r["name"]):
        zone = f" ({row['zone']})" if row["zone"] else ""
        parts.append(
            f"| {md_cell(row['name'])} | `{row['schedule']}`{zone} | {row['namespace']} | "
            f"{row['kind']} | `{row['source']}` |"
        )
    parts.append("\nA schedule is in UTC unless its cell names another time zone.\n")
    return "\n".join(parts).rstrip("\n") + "\n"


def main(argv: list[str] | None = None) -> int:
    """Build the timer rows, render the reference page, and write it if the body changed.

    Returns:
        The exit code from `finish_generator` (0 on success, non-zero on a write failure).
    """
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="output file path")
    args = parser.parse_args(argv)

    from lib.docs_provenance import finish_generator

    cluster = build_cluster_rows()
    return finish_generator(
        "docs.reference.crons",
        args.out,
        build_timer_rows(),
        lambda rows: render_markdown(rows, cluster),
        "timer",
    )


if __name__ == "__main__":
    raise SystemExit(main())
