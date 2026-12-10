"""Paths, inventory vars and the single-template renderer the `test_k8s_manifests_*` guards share.

These guards render ONE template, with `_role_context`'s context and the values a guard
overrides, to assert on its output. `_k8s_render.rendered_docs` renders every template at the
deploy's own context and does not serve that shape.
"""

import functools
from pathlib import Path

from lib.estate import host_vars, shared_vars
from lib import yaml_fast
from lib.guard_jinja_env import template_env
from lib.render_context import render_context
from lib.container_entry import ContainerEntry
from lib.render_guard import k8s_services
from jinja2 import Undefined

from lib.k8s_roles import manifest_template

from lib.k8s_yaml import install_lookup
from _helpers import K8S_ROLES
from _k8s_render import render_texts
from lib.repo_paths import K3S_DEFAULTS, has_builder


K8S = K8S_ROLES

ALL_VARS_VALUES = shared_vars()

BOX_VARS = host_vars("daniel-box")

SERVER_VARS = host_vars("daniel-server")


def _render(path: Path, **ctx) -> str:
    """Render a template with the given context; undefined values are left to raise.

    `role_path` and `lookup` are wired the same way `validate/render_lib/k8s.py` wires
    them, not just the caller's own `ctx`: this helper renders every role's
    `deployment.yaml.j2` generically, and any of them may call `lookup('file', ...)`.
    """
    if path.is_relative_to(K8S):
        ctx.setdefault("role_path", str(K8S / path.relative_to(K8S).parts[0]))
    env = template_env(path.parent, undefined_cls=Undefined)
    env.globals.update(ctx)
    install_lookup(env, ctx)
    return env.get_template(path.name).render(**ctx)


def _k8s_entries() -> tuple[ContainerEntry, ...]:
    return k8s_services()


def _route_template(role: str) -> Path | None:
    """The template a role's main IngressRoute renders from, or None if it has no route.

    Its own `templates/ingressroute.yaml.j2`, else the shared default. A guard that asked for
    the role's own path alone would stop covering the roles whose route comes from
    `k8s/templates/ingressroute-default.yaml.j2`, and these guards skip a role
    they find no template for -- so the coverage would go quietly.
    `manifest_template` is the one resolver the deploy, the docs generators and these guards
    share.
    """
    return manifest_template(role, "ingressroute.yaml", K8S)


def _route_templates(role: str) -> list[Path]:
    """Every template a role's IngressRoutes render from, main route and extra ones alike."""
    own = sorted((K8S / role / "templates").glob("ingressroute*.j2"))
    shared = _route_template(role)
    if shared is not None and shared not in own:
        own.append(shared)
    return own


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

    The main route is under `ingressroute.yaml`. A template role's come from every template
    `_route_templates` names, whatever its file lists say. A builder role's come from what its
    builder writes: its role holds no route template, and the shared default is not its route.
    `overrides` go on the role's context. The documents are shared; copy one to change it.
    """
    role = entry["name"]
    if has_builder(K8S / role):
        return _built_routes(role, tuple(sorted(overrides.items())))
    files = {}
    for tpl in _route_templates(role):
        rendered = _render(
            tpl, **_role_context(role, container_item=entry, **overrides)
        )
        if docs := _ingressroutes(rendered):
            files[tpl.name.removesuffix(".j2").replace("-default", "")] = docs
    return files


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
