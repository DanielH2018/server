"""A role's builder: the Python file that returns the role's manifests (ADR-0046).

A role with a `builder.py` renders its manifests through that file's `manifests(ctx)`.
`manifests` takes the role's render context and returns each manifest file's documents, keyed
by file name:

    def manifests(ctx: Context) -> dict[str, list[Manifest]]:
        return {"deployment.yaml": [deployment(ctx)], "service.yaml": [default_service(ctx)]}

The context is the role's render context, with each secret value as a `SecretRef`. The
modules beside this one hold the shapes that roles share. `cluster.render_tag` calls
`tag_files`, and everything after it reads the text it writes.

A builder that also defines `deferred(ctx)` writes the files of `<tag>-deferred` with it,
which Flux applies once the role's other files are ready.

A builder that also defines `verify(ctx)` or `precheck(ctx)` writes the role's `<tag>-verify`
or `<tag>-precheck` Jobs with it, in the same shape (`job_files`). Those functions read the
builder's documents as `ctx["manifests_documents"]`, each secret in them as `${key}`
(`tag_files`). The role's claims and declared Secrets come from its defaults (`claim`,
`declared_secret`).

A file of `deferred`, `verify` or `precheck` may hold an empty list. The kind's Kustomization
then stays in the bundle without that file's objects, and Flux prunes them, which is how a
retiring role empties a kind (docs/deploy/flux-deploy-plane.md, *Retiring a flux-owned
service*). Every file of `manifests` holds at least one document.

A builder may split into parts under `builder_lib/`, imported relatively, with its entry
functions in `builder.py`. A render writes no bytecode into the role. Each call of `build`
runs the builder twice in child processes (`isolation.py`), each time with other tokens in
place of the secrets. The parent swaps in the values and refuses the role when the two
builds ship different text.
"""

import copy
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from lib.k8s_roles import declared_secret_file
from lib.repo_paths import BUILDER_FILE, builder_defines
from lib.tag_kinds import TagKind
from renderer.builders import edge
from renderer.builders.isolation import (
    BuilderError,
    Context,
    Manifest,
    Shipped,
    run_builder,
)
from lib import secret_store
from renderer.renderer_lib.environment import RenderError
from renderer.renderer_lib.manifest_yaml import dump_manifests
from renderer.renderer_lib.prune_label import (
    EXEMPT_KINDS,
    PRUNE_DISABLED,
    PRUNE_LABEL,
)
from renderer.template_filters.homepage_tiles import caller_fences
from renderer.template_filters.role_label import label_documents

ENTRY = "manifests"
DEFERRED_ENTRY = "deferred"
# The caller fences of the role's services entry, beside its builder's own files.
CALLER_FENCES = "networkpolicy-fences.yaml"


def build(role_dir: Path, ctx: Context) -> dict[str, list[Manifest]]:
    """Each manifest file the builder in `role_dir` writes for `ctx`, as its documents.

    Its Jobs are left out (`job_files`), and its deferred files are not.

    Args:
        role_dir: The role's directory, which holds the builder.
        ctx: The role's render context. The builder reads each secret key in it as a
            `SecretRef` that holds a token, never the value.

    Returns:
        The documents as the builder wrote them, with each `SecretRef` as its value and
        no `homelab/role` label.

    Raises:
        SyntaxError: A file of the builder does not parse.
        ValueError: A part under `builder_lib/` defines a name only `builder.py` may,
            `manifests` writes a file with no document, or `deferred` returns no file or
            one that `manifests` writes too.
        BuilderError: The builder raised in its process, a `KeyError` for a name `ctx`
            lacks among the causes, defines no `manifests`, or ships text that depends on
            a secret's token (`isolation.run_builder`).
    """
    own, later = _manifests(role_dir, ctx)
    return {**own.built, **later.built}


def _manifests(role_dir: Path, ctx: Context) -> tuple[Shipped, Shipped]:
    """What `manifests` and `deferred` ship, the second empty for a role that defers none."""
    own = run_builder(role_dir, ctx, secret_store.names(), ENTRY)
    empty = sorted(name for name, documents in own.built.items() if not documents)
    if empty:
        raise ValueError(f"`{ENTRY}` writes {empty} with no document")
    if not builder_defines(role_dir, DEFERRED_ENTRY):
        return own, Shipped({}, {})
    later = run_builder(role_dir, ctx, secret_store.names(), DEFERRED_ENTRY)
    if not later.built:
        raise ValueError(f"`{DEFERRED_ENTRY}` returns no file")
    twice = sorted(later.built.keys() & own.built.keys())
    if twice:
        raise ValueError(f"`{ENTRY}` and `{DEFERRED_ENTRY}` both write {twice}")
    return own, later


def _exempt_from_prune(document: Manifest) -> None:
    """Set the prune label on `document`, in place, as the first of its labels.

    Raises:
        ValueError: The document carries the label with another value.
    """
    metadata = document["metadata"]
    labels = metadata.get("labels") or {}
    if labels.get(PRUNE_LABEL, PRUNE_DISABLED) != PRUNE_DISABLED:
        raise ValueError(
            f"{document['kind']}/{metadata['name']} carries {PRUNE_LABEL} as something other "
            f"than {PRUNE_DISABLED}, and C3 exempts every one of its kind from prune"
        )
    metadata["labels"] = {PRUNE_LABEL: PRUNE_DISABLED, **labels}


def texts(built: Mapping[str, list[Manifest]], label: str | None) -> dict[str, str]:
    """The text of each file of `built`, which is left as it was.

    Every PersistentVolumeClaim and Namespace carries the prune label
    (`renderer_lib/prune_label.py`), whatever `label` is.

    Args:
        built: What `build` returned.
        label: The role name to stamp as `homelab/role` on every document, or None for
            files that carry no role label.

    Raises:
        ValueError: `label_documents` or `_exempt_from_prune` refuses a document.
    """
    written = {}
    for name, documents in built.items():
        documents = copy.deepcopy(documents)
        if label is not None:
            label_documents(documents, label)
        for document in documents:
            if document.get("kind") in EXEMPT_KINDS:
                _exempt_from_prune(document)
        written[name] = dump_manifests(documents)
    return written


class TagFiles(NamedTuple):
    """The files of a builder role's own directory and of its `<tag>-deferred`.

    Attributes:
        files: The text of each file `manifests` writes, then of `CALLER_FENCES` for the
            fences the services entry gives the role, of `claim-<name>.yaml` for each
            `k8s_claims` entry and of `secret-<name>.yaml` for each declared Secret.
        deferred: The text of each file `deferred` writes, unlabelled.
        documents: The documents of each file the builder writes, deferred ones included,
            and of `CALLER_FENCES`, which `verify(ctx)` and `precheck(ctx)` read as `manifests_documents`. Each
            secret in them is Flux's `${key}`, so a Job name digested from them is the same
            in the placeholder render and in a stub render.
    """

    files: dict[str, str]
    deferred: dict[str, str]
    documents: dict[str, list[Manifest]]


def tag_files(
    tag: str,
    role_dir: Path,
    ctx: Context,
    files: set[str],
    prune: bool,
    secrets: Sequence[Mapping[str, Any]],
) -> TagFiles:
    """What a builder role's `manifests`, `deferred`, claims and declared Secrets render to.

    Args:
        tag: The deploy tag.
        role_dir: The role's directory, which holds the builder.
        ctx: The role's render context.
        files: The files the role's entry earns: `service.yaml` and `ingressroute.yaml`
            (`lib.k8s_roles.resolved_manifest_files`).
        prune: Whether each document of the tag's own files carries `homelab/role`.
        secrets: The role's `render_secrets` entries, as `cluster.secret_entries` checked
            them.

    Raises:
        RenderError: The builder fails (`build`), `manifests` leaves out a file its entry
            earns, or it writes `CALLER_FENCES` or a file a declared Secret also writes.
    """
    try:
        own, later = _manifests(role_dir, ctx)
    # A builder is the role's own code, so any exception it raises is a failed render.
    except Exception as exc:
        raise RenderError(f"{tag}/{BUILDER_FILE}: {_failure(exc)}") from exc
    built = own.built
    missing = sorted(files - built.keys())
    if missing:
        raise RenderError(
            f"{tag}: its entry earns {missing}, which its {BUILDER_FILE} does not write. "
            "Write each one, or list it in OMITTED_DEFAULTS there"
        )
    fences = _caller_fences(ctx)
    if CALLER_FENCES in built:
        raise RenderError(
            f"{tag}: its {BUILDER_FILE} writes {CALLER_FENCES}, a name the renderer keeps "
            "for the caller fences of the services entry"
        )
    declared: dict[str, list[Manifest]] = dict(fences)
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
        return TagFiles(
            texts({**built, **declared}, tag if prune else None),
            texts(later.built, None),
            {**own.digested, **later.digested, **fences},
        )
    except Exception as exc:
        raise RenderError(f"{tag}/{BUILDER_FILE}: {_failure(exc)}") from exc


def _caller_fences(ctx: Context) -> dict[str, list[Manifest]]:
    """The caller fences the role's services entry gives to the role, or no file at all."""
    fences = [
        edge.networkpolicy(ctx, *fence)
        for fence in caller_fences(ctx.get("container_item") or {}, role_owned=True)
    ]
    return {CALLER_FENCES: fences} if fences else {}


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
        RenderError: The builder fails.
        ValueError: `kind` is no kind a builder writes.
    """
    entry = kind.builder_entry
    if entry is None:
        raise ValueError(f"{kind.suffix} is written by no builder function")
    if not builder_defines(role_dir, entry):
        return {}
    try:
        return texts(
            run_builder(role_dir, ctx, secret_store.names(), entry).built, None
        )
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
