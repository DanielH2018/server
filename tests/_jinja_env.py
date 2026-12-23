"""The Jinja environment a test renders a task expression or a macro in.

Kept apart from `_helpers.py` because it imports the renderer's filter set, and with it every
template filter, which the prek hooks whose entries import `_helpers.py` would otherwise have to
run on.
"""

from jinja2 import FileSystemLoader
from jinja2.nativetypes import NativeEnvironment, NativeTemplate

from lib.guard_jinja_env import register_ansible_filters
from lib.repo_paths import SHARED_TPL
from renderer.renderer_lib import jinja_filters


def jinja_env() -> NativeEnvironment:
    """A NativeEnvironment carrying the renderer's filters and tests.

    `NativeEnvironment` returns real Python objects where a plain Jinja2 environment would hand
    back a string repr — needed by any expression under test that produces a structure rather
    than text. The filters and tests are `lib.guard_jinja_env`'s set, the one the renderer
    registers, so an expression renders against the code a render runs.
    """
    # The loader lets a template under test `{% include %}` a shared fragment from k8s/templates/;
    # without one Jinja raises `no loader for this environment specified`.
    env = NativeEnvironment(loader=FileSystemLoader(str(SHARED_TPL)))
    register_ansible_filters(env)
    env.filters["to_json"] = jinja_filters.to_json
    return env


def render_expr(expression: str, **context):
    """Render a Jinja expression through `jinja_env()`."""
    template = jinja_env().from_string(expression)
    assert isinstance(template, NativeTemplate)
    return template.render(**context)
