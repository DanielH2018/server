"""A Secret that a `kustomization.yaml` generates from files beside it.

The renderer writes the `secretGenerator` entry, and `promote` reads it back to know which
Secrets a bundle holds, so the entry's shape lives here alone.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field

from lib.json_types import JsonObject, object_or_empty


@dataclass(frozen=True)
class GeneratedSecret:
    """One `secretGenerator` entry.

    Attributes:
        name: `.metadata.name` of the Secret.
        namespace: `.metadata.namespace` of the Secret; "" when neither the entry nor its
            `kustomization.yaml` names one.
        secret_type: The Secret's `.type`.
        files: Each field's source, as `<field>=<file>`.
        labels: `.metadata.labels` of the Secret.
        annotations: `.metadata.annotations` of the Secret.
    """

    name: str
    namespace: str
    secret_type: str = "Opaque"
    files: tuple[str, ...] = ()
    labels: Mapping[str, str] = field(default_factory=dict)
    annotations: Mapping[str, str] = field(default_factory=dict)

    def entry(self) -> JsonObject:
        """The entry to write, which generates the Secret under exactly `name`."""
        kept = {"labels": self.labels, "annotations": self.annotations}
        return {
            "name": self.name,
            "namespace": self.namespace,
            "type": self.secret_type,
            "files": list(self.files),
            "options": {
                "disableNameSuffixHash": True,
                **{key: dict(value) for key, value in kept.items() if value},
            },
        }

    def document(self) -> JsonObject:
        """The Secret the entry generates, without its data."""
        return {
            "kind": "Secret",
            "metadata": {
                "name": self.name,
                "namespace": self.namespace,
                "labels": dict(self.labels),
                "annotations": dict(self.annotations),
            },
        }


def _texts(options: JsonObject, field: str) -> dict[str, str]:
    """The map `field` of an entry's `options`, with each value as text."""
    return {key: str(text) for key, text in object_or_empty(options.get(field)).items()}


def generated_secrets(index: Mapping) -> list[GeneratedSecret]:
    """Each Secret the parsed `kustomization.yaml` `index` generates.

    An entry that is no mapping generates none.
    """
    found = []
    for entry in index.get("secretGenerator") or []:
        if not isinstance(entry, dict):
            continue
        options = object_or_empty(entry.get("options"))
        found.append(
            GeneratedSecret(
                name=str(entry.get("name") or ""),
                namespace=str(entry.get("namespace") or index.get("namespace") or ""),
                secret_type=str(entry.get("type") or "Opaque"),
                files=tuple(str(source) for source in entry.get("files") or []),
                labels=_texts(options, "labels"),
                annotations=_texts(options, "annotations"),
            )
        )
    return found
