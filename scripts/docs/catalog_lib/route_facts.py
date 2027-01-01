#!/usr/bin/env python3
"""Shared route facts for the reference generators.

WHY THIS IS SEPARATE. service_catalog.py and reference/networking.py both have to
answer "is this service's route public or LAN-only", and both build the FQDN the same way.
Deriving that twice means the two pages can disagree about the same service, which is worse
than either being wrong on its own -- a reader has no way to tell which one to believe.

THE DOMAIN IS NOT RESOLVED HERE, ON PURPOSE. A route's hostname is
"<hostname>.local.<domain>", and a statically generated page cannot know whether its
reader is on the LAN name or the public one. Rather than print a label and
leave the reader to assemble a URL by hand, `fqdn()` emits a span the docs site resolves in
the browser: docs/assets/fqdn-links.js reads the domain off the URL the reader is already on
and rewrites the span into a link. That also picks the right TIER -- a reader on the LAN name
gets LAN links, a reader on the public name gets public ones -- which a baked FQDN could not
do. Without JavaScript the span still reads as the placeholder text it always did.

A role with a builder gets its facts from the IngressRoutes its stub-mode render writes
(`_built_pages`). Traefik's file provider routes a few services whose own role writes no
IngressRoute (`file_routes`). A role with neither has no route.
"""

import functools
from collections import defaultdict
from collections.abc import Mapping
import html
import re
from pathlib import Path
from typing import Any, NamedTuple

from lib.k8s_roles import resolved_manifest_files
from lib.repo_paths import has_builder

_HOST_RE = re.compile(r"Host\(`([^`]+)`\)")
_SERVICE_URL_RE = re.compile(r"https?://([^./:]+)")

LAN = "lan"
PUBLIC = "public"
NO_PAGE = "no browser page"
NO_ROUTE = "no route (infra role)"


def has_route(role_dir: Path, entry: dict) -> bool:
    """Whether the edge routes the service, by its role's IngressRoute or the file provider."""
    return "ingressroute.yaml" in resolved_manifest_files(
        role_dir.name, role_dir.parent, entry
    ) or role_dir.name in file_routes(role_dir.parent)


def route_label(role_dir: Path, entry: dict) -> str:
    """The hostname label the service answers on, such as `sonarr` or `mcp`."""
    hosts = file_routes(role_dir.parent).get(role_dir.name)
    if hosts:
        return hosts[0].partition(".")[0]
    return str(entry.get("hostname") or role_dir.name)


def reachability(role_dir: Path, entry: dict | None = None) -> str:
    """PUBLIC or LAN for a role that has a route. Callers check for a route first.

    A role is LAN when its `entry` carries `public_route: false`, or when neither its render nor
    the file provider serves a name outside `.local.`.
    """
    if entry is not None and entry.get("public_route") is False:
        return LAN
    hosts = file_routes(role_dir.parent).get(role_dir.name, ())
    if has_builder(role_dir):
        hosts += _built_page_hosts(role_dir)
    return PUBLIC if any(".local." not in host for host in hosts) else LAN


def has_page(role_dir: Path, entry: dict | None = None) -> bool:
    """Whether a browser opening the role's hostname reaches a page, so the docs may link it.

    A role whose routes are all path- and source-confined doors has nothing at `/`, and an
    entry carrying `api_only` serves a machine API there. A link to either reaches an error.
    """
    if entry is not None and "api_only" in entry:
        return False
    return has_builder(role_dir) and bool(_built_page_hosts(role_dir))


def extra_middlewares(role_dir: Path) -> dict[str, bool]:
    """The role's own Middlewares on the routes that serve its page, by name.

    The value says whether every such route carries the Middleware. False means the public
    route alone does. The rate limit, Authelia and the cookie strip are the route builder's own
    and are left out.
    """
    if not has_builder(role_dir):
        return {}
    pages = _built_pages(role_dir)
    return {
        name: all(name in page.middlewares for page in pages)
        for page in pages
        for name in page.middlewares
        if name not in ("authelia", "session-strip")
        and not name.startswith("rate-limit")
    }


def open_paths_note(entry: Mapping[str, Any], quote: str = "") -> str:
    """The note on the paths of a service Authelia gates that skip it, such as `not on /rest/`.

    It reads `not on public …` when the public name alone skips the gate, and is empty when no
    path does. `quote` goes on both sides of each path.
    """
    local = entry.get("bridge_bypass_local")
    if entry.get("public_route") is False and not local:
        return ""
    paths = ", ".join(
        f"{quote}{path}{quote}" for path in entry.get("bridge_bypass_prefixes") or ()
    )
    if not paths:
        return ""
    return f"not on {paths}" if local else f"not on public {paths}"


class _Page(NamedTuple):
    """One route of a builder role whose rule is a bare Host, which serves a page at `/`."""

    host: str
    middlewares: tuple[str, ...]


def _built_page_hosts(role_dir: Path) -> tuple[str, ...]:
    """Each hostname a builder role serves a page on."""
    return tuple(page.host for page in _built_pages(role_dir))


@functools.cache
def built_manifest_texts(role_dir: Path) -> tuple[str, ...]:
    """Each file a builder role's `manifests` writes, as its stub-mode text.

    A builder holds no template text to scan, so a catalog reads the objects it writes. The
    role's Jobs are left out: they hold no route and no claim, and a `verify(ctx)` can read
    another role's files, which a tree holding this role alone lacks. Every built image takes
    the tag `latest`, because a build context can name a file outside such a tree, and no route
    or claim reads a tag.
    """
    from renderer.builders import role as builder
    from renderer.renderer_lib.cluster import role_context
    from renderer.template_filters.secret_stubs import stub_vars

    latest = defaultdict(lambda: "latest")
    ctx = role_context(role_dir.name, stub_vars(), latest, role_dir.parent)
    return tuple(builder.texts(builder.build(role_dir, ctx), None).values())


@functools.cache
def _built_pages(role_dir: Path) -> tuple[_Page, ...]:
    """Each page a builder role serves, from its stub-mode render.

    A door confined by path and source, as `monitoring_route` writes, serves nothing at `/`
    and is left out.
    """
    from renderer.renderer_lib.documents import parse_documents

    return tuple(
        _Page(host, tuple(m["name"] for m in route.get("middlewares", [])))
        for obj, doc in parse_documents(built_manifest_texts(role_dir))
        if obj.kind == "IngressRoute"
        for route in doc["spec"]["routes"]
        if (host := _page_host(route["match"]))
    )


def _page_host(match: str) -> str | None:
    """The host a rule serves a page at `/` on, or None.

    That is a rule that is a Host and nothing else, or a Host and the same-origin clause,
    which a browser's page load passes.
    """
    from renderer.builders.edge import same_origin_clause

    host = _HOST_RE.match(match)
    if host and match[host.end() :] in ("", f" && {same_origin_clause(host[1])}"):
        return host[1]
    return None


@functools.cache
def file_routes(k8s_roles: Path) -> dict[str, tuple[str, ...]]:
    """The hostnames traefik's file provider routes to each Service, by Service name.

    The routers sit in a Secret of the traefik role, because their rules hold a token. No rule
    is a bare Host, so none of them serves a browser page.
    """
    from lib.yaml_fast import safe_load
    from renderer.renderer_lib.documents import parse_documents

    traefik = k8s_roles / "traefik"
    if not has_builder(traefik):
        return {}
    found: dict[str, list[str]] = {}
    for obj, doc in parse_documents(built_manifest_texts(traefik)):
        if obj.kind != "Secret":
            continue
        for text in (doc.get("stringData") or {}).values():
            config: Any = safe_load(text) if "routers:" in text else {}
            http = config.get("http") or {}
            for router in (http.get("routers") or {}).values():
                servers = http["services"][router["service"]]["loadBalancer"]["servers"]
                service = _SERVICE_URL_RE.match(servers[0]["url"])
                assert service, servers
                found.setdefault(service[1], []).extend(
                    _HOST_RE.findall(router["rule"])
                )
    return {name: tuple(dict.fromkeys(hosts)) for name, hosts in found.items()}


def route_cell(label: str, reach: str, *, page: bool) -> str:
    """The route column's contents for one service.

    A public service is reachable on BOTH names, so both are printed -- the public one
    first, because it is the one that works from anywhere. A route without a page
    (`has_page`) still has a caller that needs the name, so it is written as code text,
    which `linkify_fqdns` leaves alone.
    """
    names = [f"{label}.local.<domain>"]
    if reach == PUBLIC:
        names.insert(0, f"{label}.<domain>")
    notes = [] if page else [NO_PAGE]
    if reach == LAN:
        notes.append("LAN only")
    if not page:
        names = [f"`{name}`" for name in names]
    suffix = f" ({', '.join(notes)})" if notes else ""
    return " · ".join(names) + suffix


# The look-behind starts a match at a name's first character, and never inside code text.
_FQDN_RE = re.compile(r"(?<![`A-Za-z0-9.-])([A-Za-z0-9][A-Za-z0-9.-]*)\.<domain>")


def linkify_fqdns(text: str) -> str:
    """Wrap every "<host>.<domain>" placeholder so the docs site can link it.

    Applied by the MARKDOWN renderers only. The stored value stays plain text, so the
    standalone HTML artifact and every text consumer are unaffected, and a page read
    outside the docs site still shows the placeholder it always showed.
    """

    def _wrap(match: re.Match[str]) -> str:
        host = html.escape(match.group(1), quote=True)
        return f'<span class="fqdn" data-host="{host}">{host}.&lt;domain&gt;</span>'

    return _FQDN_RE.sub(_wrap, text)
