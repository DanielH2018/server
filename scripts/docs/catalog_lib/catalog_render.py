#!/usr/bin/env python3
"""The two renderings of the service catalogue: the MkDocs page and the standalone HTML.

Both read the same rows — ``build_rows`` in the generator stays the only place that reads the
tree — so a fact can never differ between the page and the artifact. The provenance banner and
the prose still name ``scripts/docs/service_catalog.py``, because that is the file a reader
has to open to find the FIELD NOTES those sentences point at.
"""

import html

from docs.catalog_lib.catalog_model import UNKNOWN, ServiceRow
from lib.docs_provenance import md_cell as _md_cell
from docs.catalog_lib.route_facts import linkify_fqdns

__all__ = [
    "render_html",
    "render_markdown",
]


# HTML rendering — Catppuccin Mocha, self-contained, inline CSS.

_CSS = """
:root {
  --base: #1e1e2e; --text: #cdd6f4; --surface0: #313244; --surface1: #45475a;
  --overlay0: #6c7086; --blue: #89b4fa; --green: #a6e3a1; --yellow: #f9e2af;
  --red: #f38ba8; --mauve: #cba6f7; --crust: #11111b;
}
* { box-sizing: border-box; }
body {
  background: var(--base); color: var(--text); font-family: system-ui, sans-serif;
  margin: 0; padding: 2rem;
}
h1 { margin-top: 0; }
p.subtitle { color: var(--overlay0); max-width: 60rem; }
.stats { display: flex; gap: 1rem; flex-wrap: wrap; margin: 1.5rem 0; }
.stat {
  background: var(--surface0); border-radius: 0.5rem; padding: 0.75rem 1rem; min-width: 9rem;
}
.stat .n { font-size: 1.5rem; font-weight: 700; display: block; }
.stat .l { color: var(--overlay0); font-size: 0.8rem; }
h2 { border-bottom: 1px solid var(--surface1); padding-bottom: 0.3rem; margin-top: 2.5rem; }
table { border-collapse: collapse; width: 100%; margin-bottom: 1rem; }
th, td { text-align: left; padding: 0.5rem 0.75rem; border-bottom: 1px solid var(--surface0); }
th { color: var(--overlay0); font-weight: 600; font-size: 0.85rem; text-transform: uppercase; }
tr:hover td { background: var(--surface0); }
.badge {
  display: inline-block; border-radius: 0.35rem; padding: 0.1rem 0.5rem;
  font-size: 0.8rem; font-weight: 600; color: var(--crust);
}
.badge-auth { background: var(--green); }
.badge-noauth { background: var(--yellow); }
.badge-unknown { background: var(--red); }
.badge-na { background: var(--overlay0); }
.muted { color: var(--overlay0); }
"""


def _badge(text: str, cls: str) -> str:
    return f'<span class="badge {cls}">{html.escape(text)}</span>'


def _auth_badge(tier: str) -> str:
    if tier.startswith(UNKNOWN):
        return _badge(tier, "badge-unknown")
    if tier.startswith("Authelia"):
        return _badge(tier, "badge-auth")
    return _badge(tier, "badge-noauth")


def _autodeploy_badge(text: str) -> str:
    if text.startswith(UNKNOWN):
        cls = "badge-unknown"
    elif text.startswith("eligible"):
        cls = "badge-auth"
    elif text.startswith("n/a"):
        cls = "badge-na"
    else:
        cls = "badge-noauth"
    return _badge(text, cls)


# The fields whose cell can read `UNKNOWN`, which both renderings count.
_FIELDS = ("node", "route", "auth_tier", "backup_tier", "autodeploy")


def _count_unknown(rows: list[ServiceRow], field: str) -> int:
    return sum(1 for r in rows if getattr(r, field).startswith(UNKNOWN))


def render_markdown(rows: list[ServiceRow]) -> str:
    """The service catalogue as a MkDocs page, one table sorted by service name.

    A sibling of render_html over the same rows, not a second derivation: build_rows()
    stays the only place that reads the tree.

    Ordering is by name rather than by input order. An unstable page would make the
    docs-refresh cron commit on every run.
    """
    from lib.docs_provenance import generated_banner

    parts = [generated_banner("scripts/docs/service_catalog.py")]
    parts.append("# Services\n")
    parts.append(
        f"{len(rows)} service(s), each a k3s role. The Node column says where its pods "
        "can run. `pinned` names the only node they schedule on, so they stop when it goes "
        "down. `prefers` names the node they run on while it is up; they move to another "
        "node when it is down. `free` lets the scheduler pick. A role with no pods in its "
        "render configures something installed elsewhere, or routes to a backend outside "
        "the cluster.\n"
    )
    parts.append("| Service | Node | Route | Auth | Backup tier | Auto-deploy |")
    parts.append("|---|---|---|---|---|---|")
    for row in sorted(rows, key=lambda r: r.name):
        cells = (
            row.name,
            row.node,
            linkify_fqdns(row.route),
            row.auth_tier,
            row.backup_tier,
            row.autodeploy,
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


def render_html(rows: list[ServiceRow]) -> str:
    """Render `rows` as the standalone HTML service-catalog artifact, one table per host.

    Args:
        rows: Service rows as returned by `build_rows`.

    Returns:
        A complete, self-contained HTML document.
    """
    stats = "".join(
        f'<div class="stat"><span class="n">{_count_unknown(rows, f)}</span>'
        f'<span class="l">unknown {f.replace("_", " ")}</span></div>'
        for f in _FIELDS
    )
    stats = (
        f'<div class="stat"><span class="n">{len(rows)}</span><span class="l">services</span></div>'
        + stats
    )
    body = "".join(
        "<tr>"
        f"<td>{html.escape(r.name)}</td>"
        f'<td class="muted">{html.escape(r.node)}</td>'
        f'<td class="muted">{html.escape(r.route)}</td>'
        f"<td>{_auth_badge(r.auth_tier)}</td>"
        f'<td class="muted">{html.escape(r.backup_tier)}</td>'
        f"<td>{_autodeploy_badge(r.autodeploy)}</td>"
        "</tr>"
        for r in sorted(rows, key=lambda r: r.name)
    )
    table = (
        "<table><thead><tr><th>Service</th><th>Node</th><th>Route</th>"
        "<th>Auth</th><th>Backup tier</th><th>Auto-deploy</th></tr></thead>"
        f"<tbody>{body}</tbody></table>"
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Homelab Service Catalog</title>
<style>{_CSS}</style>
</head>
<body>
<h1>Homelab Service Catalog</h1>
<p class="subtitle">Generated statically from inventory and k8s/roles —
never from a live deploy. "unknown" means the fact genuinely cannot be derived from the
repo alone; see scripts/docs/service_catalog.py's FIELD NOTES for why.</p>
<div class="stats">{stats}</div>
{table}
</body>
</html>
"""
