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

import ast
import copy
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

from lib.repo_paths import BUILDER_FILE
from renderer.builders.secret import plain, wrap
from renderer.builders.secret_uses import refused_uses
from renderer.renderer_lib.context import secret_keys
from renderer.renderer_lib.environment import RenderError
from renderer.renderer_lib.manifest_yaml import dump_manifests
from renderer.template_filters.role_label import label_documents

type Context = Mapping[str, Any]
type Manifest = dict[str, Any]
type Build = Callable[[Context], Mapping[str, list[Manifest]]]

ENTRY = "manifests"


def build(role_dir: Path, ctx: Context) -> dict[str, list[Manifest]]:
    """Each manifest file the builder in `role_dir` writes for `ctx`, as its documents.

    Args:
        role_dir: The role's directory, which holds the builder.
        ctx: The role's render context. The builder reads each secret key in it as a
            `SecretRef`.

    Returns:
        The documents as the builder wrote them, with each `SecretRef` as its string and
        no `homelab/role` label.

    Raises:
        ValueError: The builder defines no `manifests`, `refused_uses` finds a secret
            where it could ship changed, or a file holds no document.
        Exception: Whatever the builder raises, a `SyntaxError` and a `KeyError` for a name
            `ctx` lacks among them.
    """
    path = role_dir / BUILDER_FILE
    keys = secret_keys()
    tree = ast.parse(path.read_text(), str(path))
    refused = refused_uses(tree, keys, ENTRY)
    if refused:
        raise ValueError("a secret must ship as it was read: " + "; ".join(refused))
    module: dict[str, Any] = {"__name__": f"k8s_role_builder.{role_dir.name}"}
    exec(compile(tree, str(path), "exec"), module)
    if ENTRY not in module:
        raise ValueError(f"it defines no `{ENTRY}(ctx)`")
    entry: Build = module[ENTRY]
    built: dict[str, list[Manifest]] = {}
    for name, documents in entry(wrap(ctx, keys)).items():
        if not documents:
            raise ValueError(f"{name} holds no document")
        built[name] = cast("list[Manifest]", [plain(doc) for doc in documents])
    return built


def texts(built: Mapping[str, list[Manifest]], label: str | None) -> dict[str, str]:
    """The text of each file of `built`, which is left as it was.

    Args:
        built: What `build` returned.
        label: The role name to stamp as `homelab/role` on every document, or None for a
            role that does not arm the prune.

    Raises:
        ValueError: `label_documents` refuses a document.
    """
    written = {}
    for name, documents in built.items():
        documents = copy.deepcopy(documents)
        if label is not None:
            label_documents(documents, label)
        written[name] = dump_manifests(documents)
    return written


def tag_files(
    tag: str,
    role_dir: Path,
    ctx: Context,
    files: set[str],
    deferred: set[str],
    listed: bool,
    prune: bool,
) -> tuple[dict[str, str], dict[str, list[Manifest]]]:
    """The manifest files `render_tag` takes from `tag`'s builder.

    The builder writes the role's deferred files too, under the names
    `manifests_deferred_files` lists. Their text comes back unlabelled beside the others,
    and `render_tag` moves them to the tag's deferred directory.

    Args:
        tag: The deploy tag.
        role_dir: The role's directory, which holds the builder.
        ctx: The role's render context.
        files: The file list the template rules give the role: each top-level manifest
            template it lists, and each shared default its entry earns.
        deferred: The role's `manifests_deferred_files`.
        listed: Whether the role's defaults set `manifests_files`.
        prune: Whether the role arms the prune, so each document carries `homelab/role`.

    Returns:
        Each file's text, then each file's documents as `build` returns them, which a
        verify template digests.

    Raises:
        RenderError: The builder fails, the role also lists a manifest template or sets
            `manifests_files`, or the builder leaves out a shared default its entry earns
            or a deferred file its defaults list.
    """
    if listed:
        raise RenderError(
            f"{tag}: sets manifests_files and has a {BUILDER_FILE}, whose `manifests` "
            "names the role's files. Delete the key"
        )
    templates = sorted(
        f"{name}.j2"
        for name in files | deferred
        if (role_dir / "templates" / f"{name}.j2").is_file()
    )
    if templates:
        raise RenderError(
            f"{tag}: has a {BUILDER_FILE} and the manifest templates {templates}. A role "
            "renders its manifests through one or the other, so move each into the "
            "builder and delete it"
        )
    try:
        built = build(role_dir, ctx)
        own = {name: docs for name, docs in built.items() if name not in deferred}
        later = {name: docs for name, docs in built.items() if name in deferred}
        written = {**texts(own, tag if prune else None), **texts(later, None)}
    # A builder is the role's own code, so any exception it raises is a failed render.
    except Exception as exc:
        raise RenderError(f"{tag}/{BUILDER_FILE}: {type(exc).__name__}: {exc}") from exc
    missing = sorted(files - built.keys())
    if missing:
        raise RenderError(
            f"{tag}: its entry earns {missing}, which its {BUILDER_FILE} does not write. "
            "Write each one, or list it in manifests_exclude_files"
        )
    unwritten = sorted(deferred - built.keys())
    if unwritten:
        raise RenderError(
            f"{tag}: manifests_deferred_files lists {unwritten}, which its {BUILDER_FILE} "
            "does not write"
        )
    return written, built
