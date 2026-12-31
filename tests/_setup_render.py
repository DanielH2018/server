"""Render every host component template, for tests that need to assert on the OUTPUT.

`_k8s_render` reaches only roles with a `containers_list` entry. A census that has to span the
planes — which templates render the FSD-capable `nut_monitor_password` login — could otherwise
only scan template SOURCE, and a source scan cannot follow an alias: a template that reads the
secret through a second variable holds it while the scan sees nothing.

Each template renders from its OWN component's context: `lib.render_context` with the host
renderer's `inventory_hostname` on top.
`overrides` go on top as well, so a guard can set a secret to a sentinel and look for it, and a
default of `"{{ some_secret }}"` carries the sentinel rather than the secret's stub.

Secret values a caller does not override render as `STUB` (the `DECIDED:` rule in
`lib/render_guard.py`).
"""

from functools import cache
from pathlib import Path

from jinja2 import meta
from lib.render_context import render_context
from lib.render_guard import make_env
from lib.repo_paths import REPO
from renderer.renderer_lib.host_sources import check_defaults
from renderer.renderer_lib.host_spec import ComponentFile, load_spec
from validate.validate_lib.host_specs import load_component
from _shipped_render import render_shipped_text, template_loader

COMPONENTS = REPO / "hosts" / "components"

# The host the renderer sets `inventory_hostname` to, given a plausible value here.
HOST_RENDER_CONTEXT = {"inventory_hostname": "daniel-box"}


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
        tree = make_env().parse(tpl.read_text())
        loaded.update(
            root / name for name in meta.find_referenced_templates(tree) if name
        )
    return [tpl for tpl in templates if tpl not in loaded]


def _component_context(directory: Path, overrides: dict) -> dict:
    """The context `directory`'s templates render with.

    Its `defaults/main.yml` under the inventory, `overrides` on top, and its `component.yml`
    `defaults:` filling any name still unset.
    """
    ctx = render_context(directory, overrides=overrides)
    spec = directory / "component.yml"
    if spec.is_file():
        for key, value in load_component(spec).defaults.items():
            ctx.setdefault(key, value)
    return ctx


def role_context(role_dir: Path, overrides: dict | None = None) -> dict:
    """The resolved context one component's templates render with, `overrides` on top.

    A default that will not expand is left out, so it renders as `STUB`: some defaults call a
    filter `lib.render_context`'s light environment does not carry, which `_resolve`
    there names. A host component's `checks:` entries are in it, under `checks`.
    """
    spec = role_dir / "component.yml"
    checks = (
        check_defaults(load_spec(spec, ComponentFile), role_dir)
        if spec.is_file()
        else {}
    )
    return render_context(
        role_dir, overrides={**HOST_RENDER_CONTEXT, **checks, **(overrides or {})}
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
            contexts[directory] = _component_context(
                directory, {**HOST_RENDER_CONTEXT, **(overrides or {})}
            )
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
    The context is the component's `defaults/main.yml` beneath the inventory, with `overrides`
    on top. It leaves out the component.yml
    `defaults:`, so a sibling unit name renders as its defaults/main.yml value. The loader is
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
