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


def role_file(
    ctx: Context, path: str, role: str | None = None, rstrip: bool = True
) -> str:
    """The text of the file `path` in the role's directory, read as it is and never rendered.

    A read of another role's file puts that file in this role's render, so a change to it
    deploys this role. `lib.k8s_lookups` finds that edge by this call's text in the role's
    `builder.py`, so the call sits there, with `path` and `role` as literals.

    Args:
        ctx: The role's render context.
        path: The path from the role directory, such as `files/app.py`.
        role: The sibling role that holds the file. None for the rendering role.
        rstrip: Strip the trailing whitespace. False gives the file's exact bytes, for a
            script whose ConfigMap must hold them.
    """
    text = role_file_path(Path(ctx["role_path"]), path, role).read_text()
    return text.rstrip() if rstrip else text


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
