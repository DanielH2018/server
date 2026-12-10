#!/usr/bin/env python3
"""Shared route facts for the reference generators.

WHY THIS IS SEPARATE. service_catalog.py and reference/networking.py both have to
answer "is this service's route public or LAN-only", and both build the FQDN the same way.
Deriving that twice means the two pages can disagree about the same service, which is worse
than either being wrong on its own -- a reader has no way to tell which one to believe.

THE DOMAIN IS NOT RESOLVED HERE, ON PURPOSE. `ingressroute.yml.j2` builds the hostname as
"{{ hostname }}.local.{{ domain }}", and a statically generated page cannot know whether its
reader is on the LAN name or the public one. Rather than print a label and
leave the reader to assemble a URL by hand, `fqdn()` emits a span the docs site resolves in
the browser: docs/assets/fqdn-links.js reads the domain off the URL the reader is already on
and rewrites the span into a link. That also picks the right TIER -- a reader on the LAN name
gets LAN links, a reader on the public name gets public ones -- which a baked FQDN could not
do. Without JavaScript the span still reads as the placeholder text it always did.

STATIC PARSING ONLY: yaml.safe_load over the inventory, plain regex over template text with
its Jinja comments blanked first (`lib.jinja_comments`) -- a comment quoting `public=false`
is prose about the route, not an argument to it. A role with a builder holds no route
template to scan, so its facts come from the IngressRoutes its stub-mode render writes
(`_built_pages`).
"""

import functools
import html
import re
from pathlib import Path
from typing import NamedTuple

import yaml

from lib.estate import REPO_INVENTORY, Estate, Inventory
from lib.jinja_comments import strip_jinja_comments
from lib.k8s_roles import manifest_template
from lib.repo_paths import has_builder

# Matched against comment-stripped text: comments may explain the argument without passing it.
_PUBLIC_FALSE_RE = re.compile(r"public\s*=\s*false")
# Anchored on `{{`: a comment saying 'not ingressroute()' must not read as a call.
_INGRESSROUTE_CALL_RE = re.compile(r"\{\{-?\s*ingressroute\(")
# A rendered rule that is a Host and nothing else, which is what serves a page at `/`.
_BARE_HOST_RE = re.compile(r"Host\(`([^`]+)`\)")
_EXTRA_MW_RE = re.compile(r"extra_middlewares\s*=\s*\[([^\]]*)\]")
_QUOTED_RE = re.compile(r"['\"]([^'\"]+)['\"]")

LAN = "lan"
PUBLIC = "public"
NO_PAGE = "no browser page"


def ingressroute_templates(role_dir: Path, entry: dict | None = None) -> list[Path]:
    """Every ingressroute template a role's route is rendered from, or [] if it has no route.

    The role's own `templates/ingressroute*.j2`, plus the shared default under
    `k8s/templates/` when the role resolves `ingressroute.yaml` into its manifests and
    ships no template for it. `entry` is its containers_list entry, which decides that. The shared one has to be included or `reachability` reads the role's remaining
    templates alone: sonarr keeps only `ingressroute-monitoring.yaml.j2`, which calls
    `monitoring_route()` and never `ingressroute()`, so the service would report LAN-only.
    """
    templates = role_dir / "templates"
    own = (
        sorted(p for p in templates.glob("*.j2") if "ingressroute" in p.name)
        if templates.is_dir()
        else []
    )
    shared = manifest_template(
        role_dir.name, "ingressroute.yaml", role_dir.parent, entry
    )
    if shared is not None and shared not in own:
        own.append(shared)
    return own


def public_route_enabled(inventory: Inventory = REPO_INVENTORY) -> bool:
    """Whether the cluster-wide public Host rule is on in `inventory`'s group variables.

    Reads the plaintext group_vars rather than assuming. A missing or unreadable file is
    treated as OFF, because claiming a route is public when it is not sends a reader to a
    name that does not resolve -- the safer error is under-reporting reachability.
    """
    try:
        return bool(Estate(inventory).group_vars.get("k8s_public_route"))
    except OSError, yaml.YAMLError:
        return False


def reachability(
    role_dir: Path, inventory: Inventory = REPO_INVENTORY, entry: dict | None = None
) -> str:
    """PUBLIC or LAN for a role that has a route. Callers check for a route first.

    `entry` is the role's containers_list entry, which decides whether it takes the shared
    route; `manifest_template` has the default. Its `public_route: false` is the opt-out the
    shared default and speedtest's own route pass to the macro as `public=`.

    A role with a builder is PUBLIC when its render serves a page on a name outside
    `.local.`. That render reads the repo's own inventory, whatever `inventory` is.
    """
    if entry is not None and entry.get("public_route") is False:
        return LAN
    if has_builder(role_dir):
        hosts = _built_page_hosts(role_dir)
        return PUBLIC if any(".local." not in host for host in hosts) else LAN
    text = _route_text(role_dir, entry)
    if not _INGRESSROUTE_CALL_RE.search(text) or _PUBLIC_FALSE_RE.search(text):
        return LAN
    return PUBLIC if public_route_enabled(inventory) else LAN


def has_page(role_dir: Path, entry: dict | None = None) -> bool:
    """Whether a browser opening the role's hostname reaches a page, so the docs may link it.

    Only `ingressroute()` renders a bare Host rule. A role whose routes all come from
    `monitoring_route()` has ClientIP- and path-confined doors and nothing at `/`, and an
    entry carrying `api_only` serves a machine API there. A link to either reaches an error.
    """
    if entry is not None and "api_only" in entry:
        return False
    if has_builder(role_dir):
        return bool(_built_page_hosts(role_dir))
    return bool(_INGRESSROUTE_CALL_RE.search(_route_text(role_dir, entry)))


def extra_middlewares(role_dir: Path, entry: dict | None = None) -> tuple[str, ...]:
    """The role's own Middlewares on the route that serves its page.

    The rate limit and Authelia are on every such route and are left out. A template role
    names its own in the `extra_middlewares=` it passes to `ingressroute()`.
    """
    if has_builder(role_dir):
        return tuple(
            name
            for page in _built_pages(role_dir)[:1]
            for name in page.middlewares
            if name != "authelia" and not name.startswith("rate-limit")
        )
    listed = _EXTRA_MW_RE.search(_route_text(role_dir, entry))
    return tuple(_QUOTED_RE.findall(listed.group(1))) if listed else ()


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
    another role's files, which a tree holding this role alone lacks. Built images take no
    content tag, because a build context can name a file outside such a tree, and no route
    or claim reads a tag.
    """
    from renderer.builders import role as builder
    from renderer.renderer_lib.cluster import role_context
    from renderer.shadow_diff import stub_vars

    ctx, _ = role_context(role_dir.name, stub_vars(), built={}, roles=role_dir.parent)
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


def _route_text(role_dir: Path, entry: dict | None) -> str:
    return "\n".join(
        strip_jinja_comments(p.read_text())
        for p in ingressroute_templates(role_dir, entry)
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
