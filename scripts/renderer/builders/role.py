"""A role's builder: the Python file that returns the role's manifests (ADR-0046).

A role with a `builder.py` renders its manifests through that file's `manifests(ctx)`, where
a template role renders its top-level templates. `manifests` takes the role's render context
and returns each manifest file's documents, keyed by file name:

    def manifests(ctx: Context) -> dict[str, list[Manifest]]:
        return {"deployment.yaml": [deployment(ctx)], "service.yaml": [default_service(ctx)]}

The context is the one a template reads, with each secret value as a `SecretRef`. The
modules beside this one hold the shapes that roles share. `cluster.render_tag` calls
`tag_files`, and everything after it reads the text as it reads a template's.

The builder runs with no import, so a render writes no bytecode into the role.
"""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from lib.repo_paths import BUILDER_FILE
from renderer.builders.secret import plain, wrap
from renderer.renderer_lib.context import secret_keys
from renderer.renderer_lib.environment import RenderError
from renderer.renderer_lib.manifest_yaml import dump_manifests
from renderer.template_filters.role_label import label_documents

type Context = Mapping[str, Any]
type Manifest = dict[str, Any]
type Build = Callable[[Context], Mapping[str, list[Manifest]]]

ENTRY = "manifests"


def render(role_dir: Path, ctx: Context, label: str | None) -> dict[str, str]:
    """Each manifest file the builder in `role_dir` writes for `ctx`, as its text.

    Args:
        role_dir: The role's directory, which holds the builder.
        ctx: The role's render context. The builder reads each secret key in it as a
            `SecretRef`.
        label: The role name to stamp as `homelab/role` on every document, or None for a
            role that does not arm the prune.

    Raises:
        ValueError: The builder defines no `manifests`, a file holds no document, or
            `label_documents` refuses one.
        Exception: Whatever the builder raises, a `SyntaxError` and a `KeyError` for a name
            `ctx` lacks among them.
    """
    path = role_dir / BUILDER_FILE
    module: dict[str, Any] = {"__name__": f"k8s_role_builder.{role_dir.name}"}
    exec(compile(path.read_text(), str(path), "exec"), module)
    if ENTRY not in module:
        raise ValueError(f"it defines no `{ENTRY}(ctx)`")
    build: Build = module[ENTRY]
    texts = {}
    for name, documents in build(wrap(ctx, secret_keys())).items():
        documents = [plain(doc) for doc in documents]
        if not documents:
            raise ValueError(f"{name} holds no document")
        if label is not None:
            label_documents(documents, label)
        texts[name] = dump_manifests(documents)
    return texts


def tag_files(
    tag: str, role_dir: Path, ctx: Context, files: set[str], listed: bool, prune: bool
) -> dict[str, str]:
    """The manifest files `render_tag` takes from `tag`'s builder, each as its text.

    Args:
        tag: The deploy tag.
        role_dir: The role's directory, which holds the builder.
        ctx: The role's render context.
        files: The file list the template rules give the role: each top-level manifest
            template it lists, and each shared default its entry earns.
        listed: Whether the role's defaults set `manifests_files`.
        prune: Whether the role arms the prune, so each document carries `homelab/role`.

    Raises:
        RenderError: The builder fails, the role also lists a manifest template or sets
            `manifests_files`, or the builder leaves out a shared default its entry earns.
    """
    if listed:
        raise RenderError(
            f"{tag}: sets manifests_files and has a {BUILDER_FILE}, whose `manifests` "
            "names the role's files. Delete the key"
        )
    templates = sorted(
        f"{name}.j2"
        for name in files
        if (role_dir / "templates" / f"{name}.j2").is_file()
    )
    if templates:
        raise RenderError(
            f"{tag}: has a {BUILDER_FILE} and the manifest templates {templates}. A role "
            "renders its manifests through one or the other, so move each into the "
            "builder and delete it"
        )
    try:
        built = render(role_dir, ctx, tag if prune else None)
    # A builder is the role's own code, so any exception it raises is a failed render.
    except Exception as exc:
        raise RenderError(f"{tag}/{BUILDER_FILE}: {type(exc).__name__}: {exc}") from exc
    missing = sorted(files - built.keys())
    if missing:
        raise RenderError(
            f"{tag}: its entry earns {missing}, which its {BUILDER_FILE} does not write. "
            "Write each one, or list it in manifests_exclude_files"
        )
    return built
