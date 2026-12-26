"""A bundle built from fixture directories, and its Kustomizations read back by name."""

from collections.abc import Iterable, Mapping

from lib import yaml_fast
from lib.json_types import as_object
from renderer.renderer_lib.bundle import FLUX_INDEX, bundle_files
from renderer.renderer_lib.ordering import NO_ORDERING, Ordering

TIMEOUT = "600s"


def configmap(namespace: str = "homelab") -> dict[str, str]:
    """A directory holding one ConfigMap in `namespace`."""
    text = f"kind: ConfigMap\nmetadata:\n  name: x\n  namespace: {namespace}\n"
    return {"x.yaml": text}


def bundle(
    directories: Mapping[str, dict[str, str]],
    tags: Iterable[str],
    ordering: Ordering = NO_ORDERING,
    **kwargs,
) -> dict[str, str]:
    """The bundle that publishes `tags`, with no placeholder and no secret."""
    return bundle_files(directories, {}, tags, TIMEOUT, {}, (), ordering, **kwargs)


def kustomizations(files: Mapping[str, str]) -> dict[str, dict]:
    """Each Kustomization in the bundle's `flux/` files by name, in file order."""
    docs: list[dict] = [
        as_object(doc, path)
        for path, text in files.items()
        if path.startswith("flux/") and path != FLUX_INDEX
        for doc in yaml_fast.safe_load_all(text)
    ]
    return {doc["metadata"]["name"]: doc for doc in docs}


def depends(doc: dict) -> list[str]:
    """The names in the Kustomization's `dependsOn`."""
    return [edge["name"] for edge in doc["spec"].get("dependsOn", [])]
