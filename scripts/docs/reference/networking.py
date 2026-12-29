#!/usr/bin/env python3
"""Generate docs/reference/networking.md — what is routed, and what fronts it.

WHAT THIS ADDS OVER THE SERVICES PAGE. services.md answers "does this service have a
route". This answers "what does the edge do to a request before it arrives": whether the
route is reachable from the internet or only the LAN, and which Traefik middlewares sit in
front of it.

THE DOMAIN SUFFIX IS NOT BAKED IN. A route's hostname is
"<hostname>.local.<domain>", and every route answers on the LAN name and most on the
public one too. A baked FQDN would pick one tier for every reader, so this prints the hostname
LABEL and says so — the same choice scripts/docs/service_catalog.py records in its FIELD NOTES.

`docs.catalog_lib.route_facts` reads each route from the role's builder render, and from
traefik's file provider.

Usage::

    uv run python scripts/docs/reference/networking.py --out docs/reference/networking.md
"""

from pathlib import Path

from docs.catalog_lib.route_facts import (
    LAN,
    extra_middlewares,
    has_page,
    has_route,
    linkify_fqdns,
    open_paths,
    reachability,
    route_cell,
    route_label,
)
from lib.cli_help import ArgumentParser
from lib.container_entry import gated
from lib.estate import REPO_INVENTORY, Estate, Inventory
from lib.inventory_lists import K8S_HOST
from lib.repo_paths import K8S_ROLES, K8S_SERVICES

_ALWAYS = "rate-limit"


def build_rows(
    inventory: Inventory = REPO_INVENTORY, k8s_roles: Path = K8S_ROLES
) -> list[dict[str, str]]:
    """One row per k8s service in `inventory` that declares a route."""
    estate = Estate(inventory)
    host = K8S_HOST
    rows = []
    for entry in estate.services:
        name = str(entry["name"])
        role_dir = k8s_roles / name
        if not has_route(role_dir, entry):
            continue

        middlewares = [f"`{_ALWAYS}`"]
        if gated(entry):
            skipped = ", ".join(f"`{path}`" for path in open_paths(entry))
            middlewares.append(
                "`authelia`" + (f" (not on public {skipped})" if skipped else "")
            )
        middlewares.extend(
            f"`{name}`" + ("" if everywhere else " (public only)")
            for name, everywhere in extra_middlewares(role_dir).items()
        )

        label = route_label(role_dir, entry)
        reach = reachability(role_dir, entry)
        rows.append(
            {
                "name": name,
                "host": host,
                "reach": "LAN only" if reach == LAN else "LAN + public",
                "route": route_cell(label, reach, page=has_page(role_dir, entry)),
                "middlewares": ", ".join(middlewares),
            }
        )
    return rows


def render_markdown(rows: list[dict[str, str]]) -> str:
    """Render `rows` as the "Networking" reference page: the routes and the LAN-only tally.

    Args:
        rows: Route rows as returned by `build_rows`.

    Returns:
        The full page as Markdown text, ending in a single trailing newline.
    """
    from lib.docs_provenance import generated_banner

    parts = [generated_banner("scripts/docs/reference/networking.py")]
    parts.append("# Networking\n")
    parts.append(
        "The route each service answers on, where it is reachable from, and the middlewares "
        "in front of it.\n"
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
        "`rate-limit` is applied by the route builder in `edge.py` to every route. `authelia` is present "
        "unless the inventory entry sets `auth_exempt`, and it is what makes a request "
        "meet the SSO gate. A path listed as `not on public` skips that gate, because its callers "
        "hold no session, and the app checks them itself. The column leaves out `session-strip`, "
        "which removes the sign-in cookies on every route but the portal's. **An Authelia redirect fires in the middleware, before Traefik "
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
