"""A text payload a builder embeds: a config file or a script the role keeps as a template.

A payload stays a Jinja template because its comments and layout are part of the value. A
builder renders one with `payload` and puts the text in a ConfigMap or Secret field.
"""

from pathlib import Path

from renderer.builders.role import Context
from renderer.builders.secret import unwrap
from renderer.renderer_lib.environment import render_file, renderer_env


def payload(ctx: Context, template: str) -> str:
    """The role's own template `templates/<template>`, rendered with `ctx`.

    The template reads each secret as plain text, as every template does, and rule 5 of
    `secret_checks.py` holds it to interpolation.

    Args:
        ctx: The role's render context.
        template: The template's path under the role's `templates/`, such as
            `config/karma.yaml.j2`.
    """
    variables = unwrap(ctx)
    env = renderer_env(Path(ctx["role_path"]) / "templates", variables)
    return render_file(env, template, variables)
