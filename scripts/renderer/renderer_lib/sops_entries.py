"""A Secret whose values ship as encrypted files, never as placeholders.

Flux deletes every newline from a substitution value and types a standalone value by its text,
so a multi-line or all-digit value cannot pass through a placeholder. A role lists the Secret
that holds such a value in `render_sops_manifests`, and a placeholder render leaves that file
out. `sops_manifest_entries` holds each entry to one Secret, each field of which is exactly one
secret with a `<name>.sops.bin` file (`lib.secret_store`). A wrong entry would hide a whole
Secret from the publish and from the round trip, so every placeholder render runs the check and
exits 1 on a problem.

`attach_secret_files` is the other half. A published tag's directory gets a byte copy of each
file, and its `kustomization.yaml` a `secretGenerator` that makes the Secret from the copies.
kustomize-controller decrypts each copy first, and the generator carries the bytes unread.

`docs/deploy/homelab-render.md` is the operator's page.
"""

import re
from collections.abc import Collection, Iterable
from dataclasses import replace
from pathlib import Path

import yaml

from lib import secret_store, yaml_fast
from lib.json_types import as_object
from lib.k8s_objects import K8sObject
from renderer.renderer_lib.bundle import KUSTOMIZATION, kustomization_text
from renderer.renderer_lib.cluster import RenderedTag, RenderError, RenderRefused
from renderer.renderer_lib.generated_secrets import GeneratedSecret
from renderer.renderer_lib.placeholders import PlaceholderRender, sentinel_key

SOPS_MANIFEST_ENTRIES = "sops-manifest-entries"

# kustomize-controller takes a generator file's SOPS format from the field's name, not the
# file's, and any other format than binary yields something other than the value.
_READ_AS_ANOTHER_FORMAT = re.compile(r"\.(ya?ml|json|env|ini|dockerconfigjson)$")


def _generated(where: str, text: str) -> tuple[GeneratedSecret, list[str], list[str]]:
    """What one entry's sentinel render becomes: the Secret, its secrets, and the problems."""
    nothing = GeneratedSecret("", "")
    try:
        docs = [d for d in yaml_fast.safe_load_all(text) if d is not None]
    except yaml.YAMLError as exc:
        return nothing, [], [f"{where} does not parse: {exc}"]
    kinds = [d.get("kind") if isinstance(d, dict) else None for d in docs]
    if kinds != ["Secret"]:
        return (
            nothing,
            [],
            [
                f"{where} renders {len(docs)} documents of kinds {kinds}; an entry renders "
                "exactly one Secret"
            ],
        )
    secret = as_object(docs[0], where)
    fields, problems = {}, []
    values = {
        **as_object(secret.get("data") or {}, "data"),
        **as_object(secret.get("stringData") or {}, "stringData"),
    }
    for field, value in values.items():
        if (key := sentinel_key(str(value))) is None:
            problems.append(
                f"{where} field {field} is not the whole value of one secret"
            )
        elif _READ_AS_ANOTHER_FORMAT.search(field):
            problems.append(
                f"{where} field {field} ends like a file kustomize-controller decrypts in "
                "that file's own format; rename the field"
            )
        else:
            fields[field] = key
    if not values:
        problems.append(f"{where} holds no field")
    shape = K8sObject.from_item(secret)
    generated = GeneratedSecret(
        name=shape.name,
        namespace=shape.namespace,
        secret_type=str(secret.get("type") or "Opaque"),
        files=tuple(
            f"{field}={key}{secret_store.WHOLE_SUFFIX}"
            for field, key in sorted(fields.items())
        ),
        labels=shape.labels,
        annotations=shape.annotations,
    )
    return generated, sorted(set(fields.values())), problems


# DECIDED: no check reads a template's source for the name of such a secret. Every role has a
# builder, so a payload template that names one ships its placeholder, and rule 4 of
# `secret_checks.py` refuses that placeholder in any render that reaches the template. A branch
# no render reaches goes unchecked, one of the losses ADR-0046 accepts.
def sops_manifest_entries(
    render: PlaceholderRender, whole: Collection[str]
) -> list[str]:
    """The `sops-manifest-entries` problems of `render`, one line each; empty when clean.

    Args:
        render: A placeholder render; only its rendered tags' entries are read.
        whole: The secrets that have a `.sops.bin` file (`secret_store.whole_names`).
    """
    problems = []
    for tag, entries in sorted(render.sops_manifests.items()):
        for entry, text in sorted(entries.items()):
            where = f"{SOPS_MANIFEST_ENTRIES}: {tag}/{entry}"
            if text is None:
                problems.append(f"{where} is listed, and the role renders no such file")
                continue
            _, keys, found = _generated(where, text)
            problems += found
            problems += [
                f"{where} names {key}, which has no {secret_store.WHOLE_SUFFIX} file; "
                f"`secret.py set {key}` writes one"
                for key in keys
                if key not in whole
            ]
    return problems


def attach_secret_files(
    rendered: list[RenderedTag],
    entries: dict[str, dict[str, str | None]],
    published: Iterable[str],
    secrets_dir: Path,
) -> list[RenderedTag]:
    """`rendered` with each published tag's encrypted files copied in, and their generators.

    Args:
        rendered: The tags to write.
        entries: Each tag's entries with their sentinel renders, which
            `sops_manifest_entries` found clean.
        published: The tags the bundle publishes.
        secrets_dir: The `secrets/` directory whose `values/` holds the files.

    Raises:
        RenderRefused: A file cannot be read.
        RenderError: An entry is not one Secret of whole secrets.
    """
    attached, published = [], set(published)
    for tag in rendered:
        held = entries.get(tag.tag) if tag.tag in published else None
        if not held:
            attached.append(tag)
            continue
        files = {k: v for k, v in tag.files.items() if k != KUSTOMIZATION}
        copies, generators = {}, []
        for entry, text in sorted(held.items()):
            secret, keys, problems = _generated(f"{tag.tag}/{entry}", text or "")
            if problems:
                raise RenderError("\n".join(problems))
            generators.append(secret)
            for key in keys:
                path = secret_store.whole_file(key, secrets_dir)
                try:
                    copies[path.name] = path.read_text()
                except OSError as exc:
                    raise RenderRefused(
                        f"{tag.tag} cannot copy {path.name}: {exc}. "
                        f"`secret.py set {key}` writes it"
                    ) from exc
        files[KUSTOMIZATION] = kustomization_text(files, generators)
        attached.append(replace(tag, files={**files, **copies}))
    return attached
