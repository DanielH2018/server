"""Paths, inventory vars and the role context the `test_k8s_manifests_*` guards share.

`_route_files` renders one role's routes at the values a guard overrides, which
`_k8s_render.rendered_docs`, the whole tree at the deploy's own context, does not serve.
"""

import functools

from lib.estate import host_vars, shared_vars
from lib import yaml_fast
from lib.render_context import render_context
from lib.container_entry import ContainerEntry
from lib.render_guard import k8s_services

from _helpers import K8S_ROLES
from _k8s_render import render_texts
from lib.repo_paths import K3S_DEFAULTS


K8S = K8S_ROLES

ALL_VARS_VALUES = shared_vars()

BOX_VARS = host_vars("daniel-box")

SERVER_VARS = host_vars("daniel-server")


def _k8s_entries() -> tuple[ContainerEntry, ...]:
    return k8s_services()


def _ingressroutes(text: str) -> list[dict]:
    return [
        doc
        for doc in yaml_fast.safe_load_all(text)
        if isinstance(doc, dict) and doc.get("kind") == "IngressRoute"
    ]


@functools.cache
def _built_routes(
    role: str, overrides: tuple[tuple[str, object], ...]
) -> dict[str, list[dict]]:
    return {
        name: docs
        for _role, name, text in render_texts(dict(overrides), only=frozenset({role}))
        if (docs := _ingressroutes(text))
    }


def _route_files(entry: ContainerEntry, **overrides) -> dict[str, list[dict]]:
    """Each manifest file of `entry`'s role that holds an IngressRoute, mapped to those routes.

    The main route is under `ingressroute.yaml`, and the files are what the role's builder
    writes. `overrides` go on the role's context. The documents are shared; copy one to change
    it.
    """
    return _built_routes(entry["name"], tuple(sorted(overrides.items())))


def _role_context(role: str, **overrides) -> dict:
    """The context `role`'s templates render with in a deploy, `overrides` laid on top.

    `lib.render_context`'s, the one the validator and `_k8s_render` render with: role defaults
    under all.yml, which is Ansible's own precedence. A context built
    here by hand put the defaults over all.yml, so it agreed with the
    deploy only while no inventory key shared a name with a default.

    `overrides` go in before anything resolves, so a default that reads an overridden name
    (`x: "{{ domain }}"`) expands to the override rather than to its stub.
    """
    return render_context(K8S / role, overrides=overrides, strict=True)


K3S_DEFAULT_VALUES = yaml_fast.safe_load(K3S_DEFAULTS.read_text())
