"""A role's builder: the Python file that returns the role's manifests (ADR-0046).

A role with a `builder.py` renders its manifests through that file's `manifests(ctx)`, where
a template role renders its top-level templates. `manifests` takes the role's render context
and returns each manifest file's documents, keyed by file name:

    def manifests(ctx: Context) -> dict[str, list[Manifest]]:
        return {"deployment.yaml": [deployment(ctx)], "service.yaml": [default_service(ctx)]}

The context is the one a template reads, with each secret value as a `SecretRef`. The
modules beside this one hold the shapes that roles share. `cluster.render_tag` calls
`tag_files`, and everything after it reads the text as it reads a template's.

A builder that also defines `verify(ctx)` or `precheck(ctx)` writes the role's `<tag>-verify`
or `<tag>-precheck` Jobs with it, in the same shape (`job_files`), and keeps no template
for that kind. A builder role without the function may ship the kind's templates, which read
the builder's documents as `manifests_documents`, each secret in them as `${key}`
(`tag_files`). The role's claims and declared Secrets come
from its defaults, as a template role's do (`claim`, `declared_secret`).

A builder may split into parts under `builder_lib/`, imported relatively, with its entry
functions in `builder.py`. `source.py` beside this module parses and checks the files, and
a render writes no bytecode into the role. Each call of `build` runs the builder twice in
child processes (`isolation.py`), each time with other tokens in place of the secrets. The
parent swaps in the values and refuses the role when the two builds ship different text.
"""

import copy
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from lib.k8s_roles import declared_secret_file
from lib.repo_paths import BUILDER_FILE, builder_defines
from lib.tag_kinds import TagKind
from renderer.builders import source as builder_source
from renderer.builders.isolation import BuilderError, Shipped, run_builder
from renderer.renderer_lib.context import secret_keys
from renderer.renderer_lib.environment import RenderError
from renderer.renderer_lib.manifest_yaml import dump_manifests
from renderer.template_filters.role_label import label_documents

type Context = Mapping[str, Any]
type Manifest = dict[str, Any]

ENTRY = "manifests"


def build(
    role_dir: Path, ctx: Context, entry: str = ENTRY
) -> dict[str, list[Manifest]]:
    """Each file the builder in `role_dir` writes for `ctx`, as its documents.

    Args:
        role_dir: The role's directory, which holds the builder.
        ctx: The role's render context. The builder reads each secret key in it as a
            `SecretRef` that holds a token, never the value.
        entry: The builder function to call: `manifests`, or a Job kind's `verify` or
            `precheck`.

    Returns:
        The documents as the builder wrote them, with each `SecretRef` as its value and
        no `homelab/role` label.

    Raises:
        SyntaxError: A file of the builder does not parse.
        ValueError: Two of its files define one top-level name, or `refused_uses` finds a
            secret where it could ship changed.
        BuilderError: The builder raised in its process, a `KeyError` for a name `ctx`
            lacks among the causes, defines no `entry`, writes a file with no document, or
            ships text that depends on a secret's token (`isolation.run_builder`).
    """
    return _shipped(role_dir, ctx, entry).built


def _shipped(role_dir: Path, ctx: Context, entry: str) -> Shipped:
    """`build`, with the documents in each form `isolation.run_builder` returns."""
    sources = builder_source.parse(role_dir)
    keys = secret_keys()
    refused = builder_source.refusals(sources, keys, entry)
    if refused:
        raise ValueError("a secret must ship as it was read: " + "; ".join(refused))
    return run_builder(role_dir, sources, ctx, keys, entry)


def texts(built: Mapping[str, list[Manifest]], label: str | None) -> dict[str, str]:
    """The text of each file of `built`, which is left as it was.

    Args:
        built: What `build` returned.
        label: The role name to stamp as `homelab/role` on every document, or None for
            files that carry no prune label.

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
    secrets: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, str], dict[str, list[Manifest]]]:
    """The files of a builder role's own directory.

    They are the files `tag`'s builder writes, then `claim-<name>.yaml` for each
    `k8s_claims` entry of `ctx` and `secret-<name>.yaml` for each declared Secret.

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
        secrets: The role's `render_secrets` entries, as `cluster.secret_entries` checked
            them.

    Returns:
        Each file's text, then the documents of each file the builder writes, which a
        verify or precheck template reads as `manifests_documents`. Those are built with
        each secret as Flux's `${key}`, so a Job name digested from them is the same in the
        placeholder render, the stub render and every round-trip pass.

    Raises:
        RenderError: The builder fails, the role also lists a manifest template or sets
            `manifests_files`, the builder leaves out a shared default its entry earns or
            a deferred file its defaults list, or it writes a file a declared Secret also
            writes.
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
        built, digested = _shipped(role_dir, ctx, ENTRY)
    # A builder is the role's own code, so any exception it raises is a failed render.
    except Exception as exc:
        raise RenderError(f"{tag}/{BUILDER_FILE}: {_failure(exc)}") from exc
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
    own = {name: docs for name, docs in built.items() if name not in deferred}
    later = {name: docs for name, docs in built.items() if name in deferred}
    declared: dict[str, list[Manifest]] = {}
    for entry in ctx.get("k8s_claims") or []:
        declared[f"claim-{entry['name']}.yaml"] = [claim(ctx, entry)]
    for entry in secrets:
        name = declared_secret_file(entry["name"])
        if name in built:
            raise RenderError(
                f"{tag}: render_secrets entry `{entry['name']}` writes {name}, "
                f"which the role's {BUILDER_FILE} already writes"
            )
        declared[name] = [declared_secret(ctx, entry)]
    try:
        written = {
            **texts({**own, **declared}, tag if prune else None),
            **texts(later, None),
        }
    except Exception as exc:
        raise RenderError(f"{tag}/{BUILDER_FILE}: {_failure(exc)}") from exc
    return written, digested


def job_files(tag: str, role_dir: Path, ctx: Context, kind: TagKind) -> dict[str, str]:
    """The files of `<tag>-verify` or `<tag>-precheck` that `tag`'s builder writes, unlabelled.

    Args:
        tag: The deploy tag.
        role_dir: The role's directory, which holds the builder.
        ctx: The role's render context, with the `flux_job_*` values every such Job reads.
        kind: `VERIFY` or `PRECHECK`. The builder function of that name writes its files.

    Returns:
        Each file as its text. Empty for a role with no builder, or one that defines no
        such function.

    Raises:
        RenderError: The builder fails, or the builder writes `kind` and the role also
            ships templates for it.
        ValueError: `kind` renders from no `templates/` directory.
    """
    templates = kind.templates(role_dir / "templates")
    entry = templates.name
    if not builder_defines(role_dir, entry):
        return {}
    stray = sorted(p.name for p in templates.glob("*.yaml.j2"))
    if stray:
        raise RenderError(
            f"{tag}: its {BUILDER_FILE} defines `{entry}(ctx)` and it keeps the templates "
            f"{stray} under templates/{entry}/. Move each into the builder and delete it"
        )
    try:
        return texts(build(role_dir, ctx, entry), None)
    except Exception as exc:
        raise RenderError(f"{tag}/{BUILDER_FILE} `{entry}`: {_failure(exc)}") from exc


def _failure(exc: Exception) -> str:
    """`exc` as `<type>: <message>`, with the type the builder raised in its own process."""
    return str(exc) if isinstance(exc, BuilderError) else f"{type(exc).__name__}: {exc}"


def claim(ctx: Context, entry: Mapping[str, Any]) -> Manifest:
    """The PersistentVolumeClaim of one `k8s_claims` entry.

    Args:
        ctx: The role's render context.
        entry: `{name, size, storage_class}`, with an optional `access_modes`,
            `ReadWriteOnce` when absent, and an optional `namespace`, `k8s_namespace` when
            absent. A claim's access modes are immutable once it exists.
    """
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {
            "name": entry["name"],
            "namespace": entry.get("namespace") or ctx["k8s_namespace"],
        },
        "spec": {
            "accessModes": list(entry.get("access_modes") or ["ReadWriteOnce"]),
            "storageClassName": entry["storage_class"],
            "resources": {"requests": {"storage": entry["size"]}},
        },
    }


def declared_secret(ctx: Context, entry: Mapping[str, Any]) -> Manifest:
    """The Secret of one `render_secrets` entry.

    Args:
        ctx: The role's render context.
        entry: The entry, as `cluster.secret_entries` checked it: `{name, string_data}`
            with an optional `namespace`. `string_data` maps each Secret field to the SOPS
            key whose value it carries.
    """
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": entry["name"],
            "namespace": entry.get("namespace") or ctx["k8s_namespace"],
        },
        "type": "Opaque",
        "stringData": {
            field: ctx[key] for field, key in sorted(entry["string_data"].items())
        },
    }
