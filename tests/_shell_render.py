"""Render every Jinja-templated shell script, for tests that need to assert on the OUTPUT.

`*.sh.j2` is a template class `_k8s_render._render_all` skips, as it skips every k8s role's
`Dockerfile*.j2` (`_k8s_render.rendered_build_texts`). A guard that reads a shell template's SOURCE matches
`{{ ... }}` the moment a value it asserts on — a retry count, a URL, a threshold — moves into
a role default, and a pattern that matches nothing passes (#3178).

`scripts/validate/render_lib/` lints the scripts each host package and k8s role ships, not the
renders here. Secret values render as `STUB` (the `DECIDED:` rule in `lib/render_guard.py`), so a
guard built on this keys on field names, never on credential-shaped values.

A template is addressed by its (plane, role, name) triple rather than a role name: shell
templates live on both planes and `k8s/crowdsec` ships four of them, so a bare role name
is ambiguous. A host component's template takes `components` as its plane and the component's
name as its role, which is where its path puts them: `hosts/components/<name>/templates/`.
"""

from functools import cache
from pathlib import Path

from _setup_render import COMPONENTS
from _shipped_render import render_shipped_text
from lib.estate import role_defaults
from lib.git import tracked_matching
from lib.render_context import render_context
from lib.repo_paths import K8S_ROLES, REPO
from validate.validate_lib.host_specs import load_component, load_package


def _component_host(name: str) -> str | None:
    """The first host, by name, whose `package.yml` lists component `name`, else None."""
    for spec in sorted(COMPONENTS.parent.glob("*/package.yml")):
        if name in load_package(spec).components:
            return spec.parent.name
    return None


def template_context(path: Path, overrides: dict | None = None) -> dict:
    """The context `path` renders with: `lib.render_context`, with `overrides` on top.

    It carries the template's own defaults, because `StubUndefined` iterates empty: without them
    a `{% for %}` over a list a role declares renders its whole body away. A host component's
    template takes its `component.yml` `defaults:` and the host whose package lists the
    component, as the host renderer does.
    """
    component = path.parents[1]
    if component.parent != COMPONENTS:
        return render_context(path, overrides=overrides or {})
    spec = load_component(component / "component.yml")
    return render_context(
        None,
        _component_host(component.name),
        overrides=overrides or {},
        component_defaults={**role_defaults(component), **spec.defaults},
    )


def shell_templates() -> list[Path]:
    """Every *.sh.j2 under k8s/roles/ and under a host component's templates/."""
    return tracked_matching(
        REPO, "k8s/roles/**/*.sh.j2", "hosts/components/*/templates/*.sh.j2"
    )


def shell_template_path(plane: str, role: str, template: str) -> Path:
    """The template file for one (plane, role, name) triple, asserting it exists.

    A renamed or moved template fails here naming what is missing, rather than handing a
    caller a render of nothing.
    """
    base = COMPONENTS if plane == COMPONENTS.name else K8S_ROLES
    path = base / role / "templates" / template
    assert path.is_file(), f"no such shell template: {path}"
    return path


def _plane(path: Path) -> str:
    """`k8s` for a role template, else the directory two above it (`components`, a tmp tree's)."""
    return "k8s" if path.is_relative_to(K8S_ROLES) else path.parents[2].name


def render_shell_script(
    plane: str, role: str, template: str, overrides: dict | None = None
) -> str:
    """One shell template rendered as text, with `overrides` laid over the render context.

    Uncached, for a guard that needs a value the inventory does not hold — the artifacts sync
    guard runs the script for real and points `artifacts_peer_dir` at a `tmp_path`. A guard
    that only reads the script wants `rendered_shell_text`, which renders the tree once.

    Fails the calling test on a render error rather than returning nothing, so a template that
    stopped rendering cannot read as a script with no findings.
    """
    path = shell_template_path(plane, role, template)
    return render_shipped_text(path, template_context(path, overrides))


def render_shell_texts(
    overrides: dict, templates: list[Path] | None = None
) -> tuple[tuple[str, str, str, str], ...]:
    """`rendered_shell_texts()` with `overrides` laid over every render, uncached.

    For a census at a value the inventory does not hold: set a secret to a sentinel, and every
    script whose render reaches it carries the sentinel, aliases included (#3191).

    `lib.render_context` lays the overrides in before anything resolves and on top again
    after, so a default aliasing an overridden secret (`x: "{{ some_secret }}"`) carries the
    override rather than the secret's STUB.

    `templates` defaults to `shell_templates()`; a test hands it paths under a
    `tmp_path` tree laid out `<plane>/<role>/templates/<name>.sh.j2`.
    """
    texts = []
    for path in shell_templates() if templates is None else templates:
        rendered = render_shipped_text(path, template_context(path, overrides))
        texts.append((_plane(path), path.parents[1].name, path.name, rendered))
    return tuple(texts)


@cache
def rendered_shell_texts() -> tuple[tuple[str, str, str, str], ...]:
    """(plane, role, template name, rendered TEXT) for every `*.sh.j2` in the tree.

    The whole set is rendered rather than only what a caller asks for, so the render failure of
    a template no guard reads yet still arrives as a failure here — the reason
    `_k8s_render._render_all` raises too.

    Cached for the process: the render is a pure function of the repo tree, which no test
    writes to.
    """
    return render_shell_texts({})


def rendered_shell_text(plane: str, role: str, template: str) -> str:
    """One entry of `rendered_shell_texts`, by (plane, role, template name).

    Reads the cache rather than rendering again, and fails naming the template when the set
    does not hold it — a renamed template is a guard over nothing, not a passing guard.
    """
    for entry in rendered_shell_texts():
        if entry[:3] == (plane, role, template):
            return entry[3]
    raise AssertionError(
        f"{plane}/{role}/{template} is not among the rendered shell templates: "
        f"{sorted(e[:3] for e in rendered_shell_texts())}"
    )
