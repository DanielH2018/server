"""A text payload a builder embeds: a config file or a script the role keeps as text.

A payload stays a Jinja template because its comments and layout are part of the value. A
builder renders one with `payload` and puts the text in a ConfigMap or Secret field. A file
that must not be templated, such as a script whose braces Jinja would eat, is read with
`role_file`, a binary one with `role_file_base64`, and a file another tree owns with
`repo_file`.
"""

import base64
from pathlib import Path

from lib.role_files import repo_file_path, role_file_path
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


def role_file(ctx: Context, path: str) -> str:
    """The text of the role's own file `path`, with its trailing whitespace stripped.

    The text is read as it is and never rendered.

    Args:
        ctx: The role's render context.
        path: The path from the role directory, such as `files/app.py`.
    """
    return role_file_path(Path(ctx["role_path"]), path).read_text().rstrip()


def role_file_base64(ctx: Context, path: str) -> str:
    """The bytes of the role's own file `path` in base64, as a `binaryData` field takes them.

    Args:
        ctx: The role's render context.
        path: The path from the role directory, such as `files/icon.png`.
    """
    data = role_file_path(Path(ctx["role_path"]), path).read_bytes()
    return base64.b64encode(data).decode()


def repo_file(ctx: Context, path: str) -> str:
    """The text of the repository's file `path`, with its trailing whitespace stripped.

    The text is read as it is and never rendered. It is for a file that the role ships and
    another tree owns, such as a script under `scripts/renderer/job_files/`.

    Args:
        ctx: The role's render context.
        path: The path from the repository root.
    """
    return repo_file_path(Path(ctx["role_path"]), path).read_text().rstrip()
