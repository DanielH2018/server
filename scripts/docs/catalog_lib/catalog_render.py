#!/usr/bin/env python3
"""The service catalogue's docs page.

It renders the rows ``build_rows`` in the generator makes, which stays the only place that reads
the tree. The provenance banner and the prose name ``scripts/docs/service_catalog.py``, because
that is the file a reader has to open to find the FIELD NOTES those sentences point at.
"""

from docs.catalog_lib.catalog_model import UNKNOWN, ServiceRow
from lib.docs_provenance import md_cell as _md_cell
from docs.catalog_lib.route_facts import linkify_fqdns

# The fields whose cell can read `UNKNOWN`, which the page counts.
_FIELDS = ("node", "route", "auth_tier", "backup_tier")


def _count_unknown(rows: list[ServiceRow], field: str) -> int:
    return sum(1 for r in rows if getattr(r, field).startswith(UNKNOWN))


def render_markdown(rows: list[ServiceRow]) -> str:
    """The service catalogue as a docs page, one table sorted by service name.

    Ordering is by name rather than by input order. An unstable page would make the
    docs-refresh cron commit on every run.
    """
    from lib.docs_provenance import generated_banner

    parts = [generated_banner("scripts/docs/service_catalog.py")]
    parts.append("# All Services\n")
    parts.append(
        f"{len(rows)} service(s), each a k3s role that Flux applies, through `promote`, after "
        "its change merges. The Node column says where its pods "
        "can run. `pinned` names the only node they schedule on, so they stop when it goes "
        "down. `prefers` names the node the scheduler tries first. A pod that moved to "
        "another node stays there until it is recreated. `free` lets the scheduler pick. A "
        "role with no pods in its render configures something installed elsewhere, or routes "
        "to a backend outside the cluster.\n"
    )
    parts.append("| Service | Node | Route | Auth | Backup tier |")
    parts.append("|---|---|---|---|---|")
    for row in sorted(rows, key=lambda r: r.name):
        cells = (
            row.name,
            row.node,
            linkify_fqdns(row.route),
            row.auth_tier,
            row.backup_tier,
        )
        parts.append("| " + " | ".join(_md_cell(c) for c in cells) + " |")

    unknowns = sum(_count_unknown(rows, field) for field in _FIELDS)
    parts.append(
        f"\n## Underivable facts\n\n{unknowns} field(s) read `{UNKNOWN}`. "
        "A fact with no machine-readable source prints its reason rather than a guess — "
        "see the FIELD NOTES section of `scripts/docs/service_catalog.py` for which facts "
        "those are and why.\n"
    )
    # rstrip before the final newline: the parts already end in one, and a file ending
    # "\n\n" is rewritten by the end-of-file-fixer hook. A generated file a hook keeps
    # rewriting would fail the docs-refresh cron's commit on every run.
    return "\n".join(parts).rstrip("\n") + "\n"
