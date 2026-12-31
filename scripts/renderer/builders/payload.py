"""A text payload a builder embeds: a config file or a script the role keeps as text.

A payload stays a Jinja template because its comments and layout are part of the value. A
builder renders one with `payload` and puts the text in a ConfigMap field, or in a field of
the Secret `opaque_secret` writes. A file that must not be templated, such as a script
whose braces Jinja would eat, is read with `role_file`, a binary one with
`role_file_base64`, and a file another tree owns with `repo_file`. `role_scripts` reads a
Python script and the shared modules it imports.
"""

import base64
from collections.abc import Collection, Iterable, Sequence
from pathlib import Path

from lib.import_closure import closure
from lib.repo_paths import JOB_FILES
from lib.role_files import repo_file_path, role_file_path
from renderer.builders.role import Context, Manifest
from renderer.builders.secret_ref import SecretRef, unwrap
from renderer.renderer_lib.environment import render_file, renderer_env


def payload(ctx: Context, template: str) -> str:
    """The role's own template `templates/<template>`, rendered with `ctx`.

    The template reads each secret as plain text, as every template does. The builder's child
    holds a token there, so a transform makes the two builds differ and fails the role.

    Args:
        ctx: The role's render context.
        template: The template's path under the role's `templates/`, such as
            `config/karma.yaml.j2`.
    """
    return _render(unwrap(ctx), template)


def public_payload(ctx: Context, template: str) -> str:
    """The role's own template `templates/<template>`, rendered with no secret in reach.

    Its text holds no secret, so a builder may parse it, as monitor-bridge does to turn a
    commented YAML file into its env list. What `payload` returns holds a token for each
    secret it names, so a builder that parses it would ship text that depends on the token.

    Args:
        ctx: The role's render context.
        template: The template's path under the role's `templates/`.

    Raises:
        jinja2.UndefinedError: The template names a secret key.
    """
    public = {k: v for k, v in ctx.items() if not isinstance(v, SecretRef)}
    return _render(public, template)


def _render(variables: Context, template: str) -> str:
    values = dict(variables)
    env = renderer_env(Path(values["role_path"]) / "templates")
    return render_file(env, template, values)


def role_file(ctx: Context, path: str, *, role: str | None = None) -> str:
    """The text of a role's file `path`, with its trailing whitespace stripped.

    The text is read as it is and never rendered.

    A read of another role's file puts that file in this role's render, so a change to it
    deploys this role. `scripts/lib/k8s_lookups.py` reads a builder's source for a call that
    names another role, so a change to the file reaches the role that embeds it. It finds a
    call whose `path` and `role` are both literals.

    Args:
        ctx: The role's render context.
        path: The path from the role directory, such as `files/app.py`.
        role: The role holding the file, a sibling of the one rendering. None reads the
            rendering role's own file.
    """
    return role_file_path(Path(ctx["role_path"]), path, role).read_text().rstrip()


def rule_files(ctx: Context) -> dict[str, str]:
    """Each file of the role's `files/rules/` by name, as a rules ConfigMap's data holds it.

    The text is read as it is, so the Go templates in a rule's annotations stay intact.
    """
    rules = Path(ctx["role_path"]) / "files" / "rules"
    return {
        path.name: role_file(ctx, f"files/rules/{path.name}") + "\n"
        for path in sorted(rules.glob("*.yaml"))
    }


def role_scripts(
    ctx: Context,
    path: str,
    *,
    role: str | None = None,
    roots: Sequence[Path] = (JOB_FILES,),
    image_packages: Collection[str] = (),
) -> dict[str, str]:
    """A role's Python script and every module it imports, each under the path it mounts at.

    The script comes first. Its imports are the one list of what ships beside it: to give a
    script a shared module, import it. `lib.k8s_lookups` reads a call that names another role, as
    it reads `role_file`'s.

    Args:
        ctx: The role's render context.
        path: The script's path from the role directory, such as `files/app_verify.py`.
        role: The role holding the script. None for the rendering role.
        roots: Where a module that is not beside the script may come from. The default is the
            renderer's own directory of modules a pod script may share, each flat beside it.
        image_packages: The top-level packages the pod's image installs, such as `flask`.

    Raises:
        lib.import_closure.UnresolvedImport: The script imports a module that would not ship.
    """
    script = role_file_path(Path(ctx["role_path"]), path, role)
    return {
        name: file.read_text()
        for name, file in closure(script, roots, image_packages).items()
    }


def flat_key(path: str) -> str:
    """The ConfigMap key of the file mounted at `path`, since a key cannot hold a slash."""
    return path.replace("/", "_")


def key_items(paths: Iterable[str]) -> list[Manifest]:
    """The `items` of a ConfigMap volume that mount each `flat_key` back at its path."""
    return [{"key": flat_key(path), "path": path} for path in paths]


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


def opaque_secret(
    ctx: Context, name: str, string_data: Manifest, *, namespace: str | None = None
) -> Manifest:
    """The Opaque Secret `name` in `namespace`, the role's own for None, holding `string_data`."""
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": name, "namespace": namespace or ctx["k8s_namespace"]},
        "type": "Opaque",
        "stringData": string_data,
    }
