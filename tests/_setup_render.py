"""Render every host component template, for tests that need to assert on the OUTPUT.

`_k8s_render` reaches only roles with a `containers_list` entry. A census that has to span the
planes — which templates render the FSD-capable `nut_monitor_password` login — could otherwise
only scan template SOURCE, and a source scan cannot follow an alias: a template that reads the
secret through a second variable holds it while the scan sees nothing.

Each template renders from its OWN component's context: `role_context`, with
`_shipped_render.RENDER_STUBS` on top. `overrides` go on top as well, so a guard can set a secret to a sentinel and look for it, and a
default of `"{{ some_secret }}"` carries the sentinel rather than the secret's stub.

Secret values a caller does not override render as stubs (the `DECIDED:` rule in
`secret_stubs.py`).
"""

from functools import cache
from pathlib import Path

from jinja2 import meta
from renderer.renderer_lib.context import render_context
from lib.repo_paths import REPO
from renderer.renderer_lib.environment import strict_env
from renderer.renderer_lib.host_sources import component_sources
from renderer.renderer_lib.host_spec import ComponentFile, load_spec
from validate.validate_lib.host_specs import load_package
from _shipped_render import RENDER_STUBS, render_shipped_text, template_loader

COMPONENTS = REPO / "hosts" / "components"


def _standalone_templates(components: Path) -> list[Path]:
    """Every component template, less the shell scripts and the partials a sibling loads by name.

    A partial that a template includes or imports reaches the package only inside the template
    that loads it, so the bytes the package ships hold no render of it on its own.
    `_shell_render` renders each `*.sh.j2` with the host context it needs.
    """
    templates = sorted(
        tpl
        for tpl in components.glob("*/templates/*.j2")
        if not tpl.name.endswith(".sh.j2")
    )
    loaded = set()
    for tpl in templates:
        root, _ = template_loader(tpl)
        tree = strict_env().parse(tpl.read_text())
        loaded.update(
            root / name for name in meta.find_referenced_templates(tree) if name
        )
    return [tpl for tpl in templates if tpl not in loaded]


def _component_host(name: str) -> str:
    """The first host, by name, whose `package.yml` lists component `name`, else daniel-box."""
    for spec in sorted(COMPONENTS.parent.glob("*/package.yml")):
        if name in load_package(spec).components:
            return spec.parent.name
    return "daniel-box"


def role_context(role_dir: Path, overrides: dict | None = None) -> dict:
    """The resolved context one component's templates render with, `overrides` on top.

    As in the host renderer, its defaults are `component_sources`', beneath the vars files of
    the host whose package lists it. Its `checks:` entries are in it, under `checks`.
    """
    spec = role_dir / "component.yml"
    _, defaults = component_sources(
        load_spec(spec, ComponentFile) if spec.is_file() else {}, role_dir
    )
    host = _component_host(role_dir.name)
    return render_context(
        None,
        host,
        overrides={
            **RENDER_STUBS,
            "inventory_hostname": host,
            **(overrides or {}),
        },
        component_defaults=defaults,
    )


def component_check(component: str, check: str) -> dict:
    """The entry of `check` in a component's `checks:`, schedule and deadline filled in."""
    return role_context(COMPONENTS / component)["checks"][check]


def render_setup_texts(
    overrides: dict | None = None, components: Path = COMPONENTS
) -> tuple[tuple[str, str, str], ...]:
    """(component, template name, rendered TEXT) for every template under `components`, uncached.

    Each text is one the package renders, because a partial a sibling template loads is left
    out. A render failure raises. `components` is a parameter so a test can point it at a
    `tmp_path` tree.
    """
    contexts: dict[Path, dict] = {}
    texts = []
    for tpl in _standalone_templates(components):
        directory = tpl.parents[1]
        if directory not in contexts:
            contexts[directory] = role_context(directory, overrides)
        texts.append(
            (directory.name, tpl.name, render_shipped_text(tpl, contexts[directory]))
        )
    return tuple(texts)


# The component that took over the claude_code setup role's sources.
CLAUDE_CODE = COMPONENTS / "claude-code"


def render_component_text(
    component: str, template: str, overrides: dict | None = None
) -> str:
    """One template of a host component's `templates/`, rendered as text.

    `template` is relative to `templates/`, so `../units/<name>` reaches a unit template.
    The context is `role_context`'s. The loader is
    rooted at the component, so a template imports a sibling as `templates/<name>`, the way
    the host renderer loads it.

    Fails naming the template when the component does not ship it.
    """
    directory = COMPONENTS / component
    name = f"templates/{template}"
    assert (directory / name).is_file(), (
        f"no such component template: {directory / name}"
    )
    return render_shipped_text(directory / name, role_context(directory, overrides))


@cache
def rendered_component_text(component: str, template: str) -> str:
    """`render_component_text` at inventory values, rendered at most once per process."""
    return render_component_text(component, template)
