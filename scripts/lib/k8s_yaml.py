#!/usr/bin/env python3
"""YAML parsing for rendered k8s manifests, and the PVC names they declare and reference.

The module holds the strict loaders and the PersistentVolumeClaim helpers. The validator cross-references declared and referenced claim names across the whole tree,
which is why ``find_pvc_names`` and ``find_claim_name_refs`` are separate functions rather
than one walk.
"""

import json
from collections.abc import Hashable

import yaml
import yaml.constructor
from lib import yaml_fast

__all__ = [
    "AppTagLoader",
    "StrictKeyLoader",
    "find_claim_name_refs",
    "find_pvc_names",
    "parse_docs",
    "to_json_stub",
    "yaml_error",
]


def yaml_error(rendered: str) -> str | None:
    """Return an error string if ``rendered`` is not parseable YAML, else None.

    Also parses YAML *embedded* in ConfigMap/Secret values. The manifest wrapping Traefik's
    static config and Authelia's configuration.yml is trivially valid whatever those blobs
    contain — they are opaque block scalars to the outer document — so checking only the
    outer YAML would miss precisely the indentation bugs that matter most here.
    """
    try:
        docs = list(yaml.load_all(rendered, Loader=StrictKeyLoader))
    except yaml.YAMLError as exc:
        return f"invalid YAML: {exc}"

    for doc in docs:
        if not isinstance(doc, dict) or doc.get("kind") not in ("ConfigMap", "Secret"):
            continue
        for field in ("data", "stringData"):
            for key, value in (doc.get(field) or {}).items():
                if not key.endswith((".yml", ".yaml")) or not isinstance(value, str):
                    continue
                try:
                    yaml.load(value, Loader=AppTagLoader)
                except yaml.YAMLError as exc:
                    return f"invalid embedded YAML in {field}.{key}: {exc}"
    return None


class StrictKeyLoader(yaml_fast.Loader):
    """SafeLoader that rejects a duplicate mapping key instead of letting the last one win.

    Plain YAML treats a repeated key as an overwrite: the document stays valid, kubectl
    applies it, and only the final value takes effect. That is how homepage ended up with
    both `automountServiceAccountToken: true` (needed by its kubernetes widget) and a
    `false` inherited from the estate-wide 02e9cfac sweep in one pod spec — the widget would
    have gone dark with every check green. A rebase or a merge that lands two edits in the
    same block is the way this arrives, so it needs catching at render time, not by reading.
    """

    def construct_mapping(
        self, node: yaml.MappingNode, deep: bool = False
    ) -> dict[Hashable, object]:
        """Construct `node` as a mapping, raising on a duplicate key instead of overwriting it.

        Raises:
            yaml.constructor.ConstructorError: `node` has two entries for the same key, or a
                key that is itself a mapping or a list, as an unquoted `{{ var }}` value is.
        """
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, Hashable):
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    "found unhashable key",
                    key_node.start_mark,
                )
            if key in seen:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"duplicate key {key!r} — the later value silently wins",
                    key_node.start_mark,
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


class AppTagLoader(StrictKeyLoader):
    """SafeLoader that tolerates application-defined tags in EMBEDDED config.

    home-assistant's configuration.yaml uses ``!include``/``!secret``. The structure is still
    fully parsed — only the tag resolves to a placeholder. HA's own files get deep validation
    from validate-ha-config; this guard just proves the ConfigMap embeds well-formed YAML.
    """


AppTagLoader.add_multi_constructor("!", lambda loader, suffix, node: f"<{suffix}>")


def to_json_stub(value: object, **kwargs) -> str:
    """Ansible's ``to_json`` for looked-up templates.

    ``default=str`` so a StubUndefined serializes as its placeholder instead of aborting the render.
    Other keywords, such as ``ensure_ascii=False``, reach ``json.dumps`` as Ansible's filter
    passes them.
    """
    return json.dumps(value, default=str, **kwargs)


def parse_docs(rendered: str) -> list:
    """Parse a rendered manifest into its YAML documents, the same way yaml_error does.

    Only called after yaml_error has already confirmed the render is valid YAML — a raise here would
    be a bug in this function, not in the manifest.
    """
    return list(yaml.load_all(rendered, Loader=StrictKeyLoader))


def find_pvc_names(doc: object) -> list[str]:
    """Return the name of the PVC `doc` declares, if it is one.

    A rendered manifest is one object per document, so this is a direct check, not a
    recursive search.
    """
    if isinstance(doc, dict) and doc.get("kind") == "PersistentVolumeClaim":
        name = (doc.get("metadata") or {}).get("name")
        if isinstance(name, str):
            return [name]
    return []


def find_claim_name_refs(node: object) -> list[str]:
    """Every `persistentVolumeClaim.claimName` in a parsed manifest, wherever it is nested.

    A Deployment/DaemonSet has it at spec.template.spec.volumes[]; a CronJob one level deeper
    through spec.jobTemplate; a bare Pod at spec.volumes[] directly. Walked generically instead
    of hardcoded per-kind paths, so a shape this wasn't written for (a future StatefulSet, say)
    is still covered rather than silently skipped.
    """
    refs: list[str] = []
    if isinstance(node, dict):
        pvc = node.get("persistentVolumeClaim")
        if isinstance(pvc, dict) and isinstance(pvc.get("claimName"), str):
            refs.append(pvc["claimName"])
        for value in node.values():
            refs.extend(find_claim_name_refs(value))
    elif isinstance(node, list):
        for item in node:
            refs.extend(find_claim_name_refs(item))
    return refs
