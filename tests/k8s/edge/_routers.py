"""Every router Traefik serves, read from the render: IngressRoutes and file-provider routers.

The livesync gate's routers live in a Secret's stringData, where no IngressRoute check sees them.
"""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from _k8s_render import rendered_docs
from lib import yaml_fast

_HOST = re.compile(r"Host\(`([^`]+)`\)")
_CRD_SUFFIX = "@kubernetescrd"

# (namespace, name) of a Middleware or TLSOption.
Ref = tuple[str, str]

# Named public routers a walk must find, so it cannot pass on an empty census.
PUBLIC_ROUTERS = frozenset(
    {
        "karakeep-public",
        "karakeep-public-api-trpc",
        "grafana-public",
        "livesync-sync-public",
    }
)


@dataclass(frozen=True)
class Router:
    """One router; `namespace` is `file` for a file-provider one."""

    name: str
    match: str = ""
    middlewares: tuple[Ref, ...] = ()
    tls_option: Ref | None = None
    role: str = ""
    namespace: str = ""
    entry_points: tuple[str, ...] = ()
    services: tuple[str, ...] = ()

    @property
    def local_hosts(self) -> set[str]:
        return {h for h in _HOST.findall(self.match) if ".local." in h}

    @property
    def public_hosts(self) -> set[str]:
        return set(_HOST.findall(self.match)) - self.local_hosts


def _file_ref(ref: str, rendered: set[Ref]) -> Ref:
    """Resolve a file-provider `<namespace>-<name>@kubernetescrd` reference.

    Both halves may contain dashes, so each split is tried against what is rendered. An
    unresolvable reference keeps its first split, which a caller reports as missing.
    """
    if not ref.endswith(_CRD_SUFFIX):
        return "file", ref
    body = ref.removesuffix(_CRD_SUFFIX)
    splits = [(body[:i], body[i + 1 :]) for i, c in enumerate(body) if c == "-"]
    return next(
        (s for s in splits if s in rendered), splits[0] if splits else ("", body)
    )


def _file_routers(role: str, doc: dict, rendered: set[Ref]) -> Iterator[Router]:
    for text in (doc.get("stringData") or {}).values():
        # Only a Traefik dynamic-config document declares routers.
        loaded = yaml_fast.safe_load(text) if "routers:" in text else None
        if not isinstance(loaded, dict):
            continue
        config: dict = loaded
        for name, spec in ((config.get("http") or {}).get("routers") or {}).items():
            option = (spec.get("tls") or {}).get("options")
            yield Router(
                name=name,
                match=spec.get("rule", ""),
                middlewares=tuple(
                    _file_ref(m, rendered) for m in spec.get("middlewares") or []
                ),
                tls_option=_file_ref(option, rendered) if option else None,
                role=role,
                namespace="file",
                entry_points=tuple(spec.get("entryPoints") or []),
                services=(spec["service"],) if "service" in spec else (),
            )


def routers(docs: Iterable[tuple[str, str, dict]]) -> Iterator[Router]:
    """Each router in `docs`, which are `rendered_docs()` entries."""
    docs = list(docs)
    rendered = {
        (d["metadata"].get("namespace", ""), d["metadata"]["name"])
        for _role, _tpl, d in docs
        if d["kind"] in ("Middleware", "TLSOption")
    }
    for role, _tpl, doc in docs:
        if doc["kind"] == "Secret":
            yield from _file_routers(role, doc, rendered)
        if doc["kind"] != "IngressRoute":
            continue
        namespace, spec = doc["metadata"].get("namespace", ""), doc["spec"]
        option = (spec.get("tls") or {}).get("options")
        for route in spec.get("routes") or []:
            yield Router(
                name=doc["metadata"]["name"],
                match=route.get("match", ""),
                middlewares=tuple(
                    (m.get("namespace", namespace), m["name"])
                    for m in route.get("middlewares") or []
                ),
                tls_option=(option.get("namespace", namespace), option["name"])
                if option
                else None,
                role=role,
                namespace=namespace,
                entry_points=tuple(spec.get("entryPoints") or []),
                services=tuple(s["name"] for s in route.get("services") or []),
            )


def rendered_routers() -> list[Router]:
    return list(routers(rendered_docs()))


def rendered(kind: str) -> dict[Ref, dict]:
    """Every rendered document of `kind`, by (namespace, name)."""
    return {
        (doc["metadata"].get("namespace", ""), doc["metadata"]["name"]): doc
        for _role, _tpl, doc in rendered_docs()
        if doc["kind"] == kind
    }
