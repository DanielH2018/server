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
(`_built_pages`). A role with no builder has no route.
"""

import functools
from collections import defaultdict
import html
import re
from pathlib import Path
from typing import NamedTuple

from lib.repo_paths import has_builder

# A rendered rule that is a Host and nothing else, which is what serves a page at `/`.
_BARE_HOST_RE = re.compile(r"Host\(`([^`]+)`\)")

LAN = "lan"
PUBLIC = "public"
NO_PAGE = "no browser page"


def reachability(role_dir: Path, entry: dict | None = None) -> str:
    """PUBLIC or LAN for a role that has a route. Callers check for a route first.

    A role is LAN when its `entry` carries `public_route: false`, when it has no builder, or
    when its render serves no page on a name outside `.local.`.
    """
    if entry is not None and entry.get("public_route") is False:
        return LAN
    if not has_builder(role_dir):
        return LAN
    hosts = _built_page_hosts(role_dir)
    return PUBLIC if any(".local." not in host for host in hosts) else LAN


def has_page(role_dir: Path, entry: dict | None = None) -> bool:
    """Whether a browser opening the role's hostname reaches a page, so the docs may link it.

    A role whose routes are all path- and source-confined doors has nothing at `/`, and an
    entry carrying `api_only` serves a machine API there. A link to either reaches an error.
    """
    if entry is not None and "api_only" in entry:
        return False
    return has_builder(role_dir) and bool(_built_page_hosts(role_dir))


def extra_middlewares(role_dir: Path) -> tuple[str, ...]:
    """The role's own Middlewares on the route that serves its page.

    The rate limit and Authelia are on every such route and are left out.
    """
    if not has_builder(role_dir):
        return ()
    return tuple(
        name
        for page in _built_pages(role_dir)[:1]
        for name in page.middlewares
        if name != "authelia" and not name.startswith("rate-limit")
    )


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
    from renderer.shadow_diff import stub_vars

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
        _Page(host.group(1), tuple(m["name"] for m in route.get("middlewares", [])))
        for obj, doc in parse_documents(built_manifest_texts(role_dir))
        if obj.kind == "IngressRoute"
        for route in doc["spec"]["routes"]
        if (host := _BARE_HOST_RE.fullmatch(route["match"]))
    )


def route_cell(label: str, reach: str, *, page: bool) -> str:
    """The route column's contents for one service, as plain text.

    A public service is reachable on BOTH names, so both are printed -- the public one
    first, because it is the one that works from anywhere. A route without a page
    (`has_page`) names no hostname, so `linkify_fqdns` finds nothing to link.
    """
    if not page:
        return NO_PAGE + (" (LAN only)" if reach == LAN else "")
    if reach == PUBLIC:
        return f"{label}.<domain> · {label}.local.<domain>"
    return f"{label}.local.<domain> (LAN only)"


_FQDN_RE = re.compile(r"([A-Za-z0-9][A-Za-z0-9.-]*)\.<domain>")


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
