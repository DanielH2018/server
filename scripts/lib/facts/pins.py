"""Which tag the tree pins for each image, for the ``version-as-fact`` lint.

The lint compares a tag restated in prose with the tag a variable file pins.
"""

import re
from pathlib import Path

from .citations import tracked_files

_VAR_FILES = re.compile(
    r"^(?:k8s/roles/[^/]+/defaults/[^/]+|(?:estate|k8s|hosts|hosts/[^/]+)/vars)\.ya?ml$"
)
# Git's `*` crosses `/`, so these list a superset of the pattern above.
_PIN_FILE_GLOBS = (
    "k8s/roles/*/defaults/*",
    "estate/vars.*",
    "k8s/vars.*",
    "hosts/*vars.*",
)
_IMAGE_VAR = re.compile(r"^(?P<var>[a-z0-9_]+_image):\s*['\"]?(?P<ref>[^\s'\"]+)", re.M)


def split_image_ref(ref: str) -> tuple[str, str] | None:
    """``(name, tag)`` of an ``image:tag[@digest]`` reference, or None when it carries no tag.

    The tag colon is the last one after the last slash, so a registry port
    (``host:5000/img:1.0``) stays part of the name.
    """
    ref = ref.split("@", 1)[0]
    colon = ref.rfind(":")
    if colon <= ref.rfind("/") or colon in (0, len(ref) - 1):
        return None
    return ref[:colon], ref[colon + 1 :]


def image_pins(repo: Path) -> dict[str, tuple[tuple[str, str, str], ...]]:
    """Image name -> every tracked ``(tag, variable, file)`` that pins it, in file then line order."""
    found: dict[str, list[tuple[str, str, str]]] = {}
    for rel in sorted(tracked_files(repo, _PIN_FILE_GLOBS)):
        if not _VAR_FILES.match(rel):
            continue
        for m in _IMAGE_VAR.finditer((repo / rel).read_text(encoding="utf-8")):
            ref = m.group("ref")
            parts = None if "{{" in ref else split_image_ref(ref)
            if parts:
                found.setdefault(parts[0], []).append((parts[1], m.group("var"), rel))
    return {name: tuple(pins) for name, pins in found.items()}
