"""Render one host component or role template to the bytes the renderer ships.

The renderer renders a host component through `renderer_lib.environment.strict_env` and
`render_file`, and a k8s role's embedded script through the same pair. That environment drops
a template's last newline and `render_file` pads it as Ansible's template module does, so an
`{% include %}` loses its last newline. `template_env` alone keeps it, so a guard rendering
through it can pass on text the package never ships.

`_setup_render` and `_shell_render` render here, each over its own context. A name nothing
defines renders as `StubUndefined`, because a test has no SOPS secrets and must not abort on the
first one.
"""

from pathlib import Path

from lib.k8s_yaml import to_json_stub
from lib.render_guard import StubUndefined
from renderer.renderer_lib.environment import render_file, strict_env


def template_loader(tpl: Path) -> tuple[Path, str]:
    """The directory `tpl`'s environment is rooted at, and the name it loads by.

    A host component template, under `templates/` or `units/`, loads from the component, as the
    host renderer loads it, so its `templates/<name>` imports resolve. Any other template loads
    from its own directory.
    """
    if (tpl.parents[1] / "component.yml").is_file():
        return tpl.parents[1], f"{tpl.parent.name}/{tpl.name}"
    return tpl.parent, tpl.name


def render_shipped_text(tpl: Path, ctx: dict) -> str:
    """Render `tpl` to the bytes the renderer ships, with `StubUndefined` for missing names.

    `ctx` reaches the template as variables only, as in `renderer_lib/host.py`. The renderer's
    `to_json` refuses a stubbed secret, so the environment carries `to_json_stub`, which writes
    the same JSON for plain data.

    Raises:
        AssertionError: Naming `tpl`, when the render fails, so a template that stopped
            rendering cannot drop out of a census built on this.
    """
    root, name = template_loader(tpl)
    env = strict_env(root, undefined_cls=StubUndefined)
    env.filters["to_json"] = to_json_stub
    try:
        return render_file(env, name, ctx)
    except Exception as exc:
        raise AssertionError(f"{tpl}: {type(exc).__name__}: {exc}") from exc
