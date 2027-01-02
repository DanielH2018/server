"""Filters deriving homepage's tile links and widget edges from containers_list.

A homepage widget that dials a Service's ClusterIP needs that Service's NetworkPolicy to admit
`app: homepage`, because the namespace baseline admits only traefik, prometheus and the node
CIDRs. Before #3691 the edge was written twice: the widget URL in homepage's
`services.yaml.j2`, and `homepage` in the target entry's `netpol_from`. A test kept the two
lists equal.

One key now carries both halves. `homepage_widget: true` on an entry means "homepage dials my
ClusterIP". `netpol_callers` adds `homepage` to the callers every fence renderer reads,
homepage's own outbound policy lists the entry, and `homepage_widget_url` is the only way a tile
builds that ClusterIP URL. It refuses an entry without the key, so a widget URL and its edge
cannot disagree.

`homepage_href` builds a tile's link from the entry's `hostname`, so a renamed route moves the
tile with it.

`environment.strict_env` registers the two a template calls, so a `ValueError` fails the render as a
`FilterError` prefixed with the filter's name, before any apply.
"""

from collections.abc import Mapping, Sequence
from typing import Any

HOMEPAGE_APP = "homepage"


def _entry(
    containers_list: Sequence[Mapping[str, Any]] | None, name: str
) -> Mapping[str, Any]:
    for entry in containers_list or []:
        if entry["name"] == name:
            return entry
    raise ValueError(f"no containers_list entry is named {name!r}")


def netpol_callers(entry: Mapping[str, Any]) -> list[str]:
    """The `app` labels an entry's caller fence admits.

    That is the entry's `netpol_from`, plus `homepage` when the entry sets `homepage_widget`.
    Every template that renders an entry's fence reads this, never `netpol_from` alone, so a
    widget's edge reaches a role-owned fence too.
    """
    callers = list(entry.get("netpol_from") or [])
    if entry.get("homepage_widget") and HOMEPAGE_APP not in callers:
        callers.append(HOMEPAGE_APP)
    return callers


def caller_fences(
    entry: Mapping[str, Any], role_owned: bool
) -> list[tuple[str, int, list[str]]]:
    """The caller fences of `entry` that its own role ships, or those netpol-baseline does.

    Each is its app, port and callers. First the entry's own, from `netpol_callers` and its
    `port`, which `netpol_role_owned` hands to the role. Then one per `netpol_fences` item, for
    a pod of the role that has no entry or an entry with no `port`, which `role_owned` hands
    to the role.
    """
    own = netpol_callers(entry)
    if entry.get("netpol_role_owned", False) != role_owned:
        own = []
    return [
        *([(entry["name"], entry["port"], own)] if own else []),
        *(
            (f["app"], f["port"], f["from"])
            for f in entry.get("netpol_fences") or []
            if f.get("role_owned", False) == role_owned
        ),
    ]


def homepage_widget_url(
    containers_list: Sequence[Mapping[str, Any]] | None, name: str, namespace: str
) -> str:
    """`http://<name>.<namespace>.svc.cluster.local:<port>` for entry `name`'s Service.

    Raises ValueError when no entry is named `name`, when it has no `port`, or when it does
    not set `homepage_widget: true`. The last is the point: without the key the entry's fence
    does not admit homepage, and the widget would render as a widget-proxy error while
    homepage stays 1/1.
    """
    entry = _entry(containers_list, name)
    if not entry.get("homepage_widget"):
        raise ValueError(
            f"containers_list entry {name!r} does not set `homepage_widget: true`, so its "
            "NetworkPolicy does not admit homepage. Set the key on the entry."
        )
    if entry.get("port") is None:
        raise ValueError(f"containers_list entry {name!r} has no `port`")
    return f"http://{name}.{namespace}.svc.cluster.local:{int(entry['port'])}"


def homepage_href(
    containers_list: Sequence[Mapping[str, Any]] | None,
    name: str,
    domain: str,
    path: str = "/",
    lan: bool = False,
) -> str:
    """`https://<hostname>[.local].<domain><path>` for entry `name`'s route.

    `lan=True` names the `.local.` host, for a route that matches no public name (longhorn,
    the deploy queue), as does an entry's `public_route: false`. Raises ValueError when no
    entry is named `name` or it has no `hostname`, so a tile cannot link to an undeclared route.
    """
    entry = _entry(containers_list, name)
    if not entry.get("hostname"):
        raise ValueError(f"containers_list entry {name!r} has no `hostname`")
    lan_only = lan or entry.get("public_route") is False
    return f"https://{entry['hostname']}{'.local' if lan_only else ''}.{domain}{path}"
