#!/usr/bin/env python3
"""Generate docs/reference/networking.md — what is routed, and what fronts it.

WHAT THIS ADDS OVER THE SERVICES PAGE. services.md answers "does this service have a
route". This answers "what does the edge do to a request before it arrives": whether the
route is reachable from the internet or only the LAN, and which Traefik middlewares sit in
front of it.

THE DOMAIN SUFFIX IS NOT BAKED IN. `ingressroute.yml.j2` builds the hostname as
"{{ hostname }}.local.{{ domain }}", and every route answers on the LAN name and most on the
public one too. A baked FQDN would pick one tier for every reader, so this prints the hostname
LABEL and says so — the same choice scripts/docs/service_catalog.py records in its FIELD NOTES.

STATIC PARSING ONLY: yaml.safe_load over the inventory, plain regex over template text.

Usage::

    uv run python scripts/docs/reference/networking.py --out docs/reference/networking.md
"""

import re
from pathlib import Path

from docs.catalog_lib.route_facts import (
    LAN,
    has_page,
    ingressroute_templates,
    linkify_fqdns,
    reachability,
    route_cell,
)
from lib.cli_help import ArgumentParser
from lib.container_entry import gated
from lib.estate import REPO_INVENTORY, Estate, Inventory
from lib.inventory_lists import K8S_HOST
from lib.repo_paths import K8S_ROLES, K8S_SERVICES

_ALWAYS = "rate-limit"

_EXTRA_MW_RE = re.compile(r"extra_middlewares\s*=\s*\[([^\]]*)\]")
_QUOTED_RE = re.compile(r"['\"]([^'\"]+)['\"]")


def build_rows(
    inventory: Inventory = REPO_INVENTORY, k8s_roles: Path = K8S_ROLES
) -> list[dict[str, str]]:
    """One row per k8s service in `inventory` that declares a route."""
    estate = Estate(inventory)
    host = K8S_HOST
    rows = []
    for entry in estate.services:
        name = entry["name"]
        templates = ingressroute_templates(k8s_roles / str(name), entry)
        if not templates:
            continue
        text = "\n".join(p.read_text() for p in templates)

        middlewares = [_ALWAYS]
        if gated(entry):
            middlewares.append("authelia")
        match = _EXTRA_MW_RE.search(text)
        if match:
            middlewares.extend(_QUOTED_RE.findall(match.group(1)))

        label = str(entry.get("hostname", name))
        reach = reachability(k8s_roles / str(name), inventory, entry)
        rows.append(
            {
                "name": str(name),
                "host": host,
                "hostname": label,
                "reach": "LAN only" if reach == LAN else "LAN + public",
                "route": route_cell(
                    label, reach, page=has_page(k8s_roles / str(name), entry)
                ),
                "middlewares": ", ".join(f"`{m}`" for m in middlewares),
            }
        )
    return rows


def render_markdown(rows: list[dict[str, str]]) -> str:
    """Render `rows` as the "Networking" reference page: the topology map, the routes and the LAN-only tally.

    Args:
        rows: Route rows as returned by `build_rows`.

    Returns:
        The full page as Markdown text, ending in a single trailing newline.
    """
    from lib.docs_provenance import generated_banner

    parts = [generated_banner("scripts/docs/reference/networking.py")]
    parts.append("# Networking\n")
    parts.append(
        "How a request reaches a workload, what it runs on, and the route each service "
        "answers on.\n"
    )
    parts.append(
        "## Topology\n\n"
        "![Homelab infrastructure map](../assets/generated/infra-map.svg)\n\n"
        "The diagram's *shape* is fixed. The request path, the two cluster nodes, the "
        "Longhorn backup chain and the Pi's LAN-only plane live in role templates and "
        "Traefik middleware rather than in `containers_list`, so they cannot be derived. "
        "Every name, address, count and status colour on it is read from the inventory and "
        "the live cluster.\n\n"
        "A box whose status colour reads unknown was not reachable when the diagram was "
        "generated. The render degrades to declared-only rather than failing, so a partial "
        "map is expected after a cluster restart and is not itself a fault.\n\n"
        "`scripts/infra_map/gen_infra_map.py --format svg` writes the image. The same "
        "script's default HTML output is the standalone artifact page at "
        "`~/.claude/artifacts/homelab-infra-map.html`, which carries the live-state tables "
        "this page does not.\n"
    )
    parts.append(f"## Routes\n\n{len(rows)} routed k8s service(s).\n")
    parts.append(
        '!!! note "The domain is filled in by your browser"\n'
        "    A route answers on the LAN name, the public name or both, and a static page "
        "cannot know which one you are on, so the generator writes `<domain>`. On the "
        "docs site the routes below become links, built from the domain of the URL you are "
        "reading this on — so you get LAN links on the LAN name and public links on the "
        "public one.\n"
    )

    lan_only = [r for r in rows if r["reach"] == "LAN only"]
    parts.append(
        f"\n{len(lan_only)} route(s) are LAN-only, and the rest answer on both names. "
        "The absent Host rule is what keeps a LAN-only route off the internet, not DNS — "
        "the Cloudflare wildcard resolves any name.\n"
    )

    parts.append("| Service | Host | Route | Reachable from | Middlewares |")
    parts.append("|---|---|---|---|---|")
    for row in sorted(rows, key=lambda r: r["name"]):
        parts.append(
            f"| {row['name']} | {row['host']} | {linkify_fqdns(row['route'])} | "
            f"{row['reach']} | {row['middlewares']} |"
        )

    parts.append(
        "\n## Reading the middleware column\n\n"
        "`rate-limit` is applied by the shared macro to every route. `authelia` is present "
        "unless the inventory entry sets `auth_exempt`, and it is what makes a request "
        "meet the SSO gate. **An Authelia redirect fires in the middleware, before Traefik "
        "proxies to the workload** — so a 302 from a route proves the edge is up, and "
        "nothing about whether the backend is healthy.\n"
    )
    return "\n".join(parts).rstrip("\n") + "\n"


def main(argv: list[str] | None = None) -> int:
    """Build the route rows, render the reference page, and write it if the body changed.

    Returns:
        The exit code from `finish_generator` (0 on success, non-zero on a write failure).
    """
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="output file path")
    parser.add_argument("--services", type=Path, default=K8S_SERVICES)
    parser.add_argument("--k8s-roles", type=Path, default=K8S_ROLES)
    args = parser.parse_args(argv)

    from lib.docs_provenance import finish_generator

    rows = build_rows(Inventory(services=args.services), args.k8s_roles)
    return finish_generator(
        "docs.reference.networking", args.out, rows, render_markdown, "route"
    )


if __name__ == "__main__":
    raise SystemExit(main())
