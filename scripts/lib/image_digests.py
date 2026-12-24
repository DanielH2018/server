"""The digest each built image is pinned at: one JSON map from `<name>:<content tag>` to a digest.

Three files carry the map through a promotion:

- `known-digests.json`, what the newest signed bundle recorded (`promote.py known-digests`);
- `image-digests.json`, what the `contexts` job reused (`ci_images.py reuse`), or the `images`
  job reused or pushed (`ci_images.py push`);
- `images/digests.json` in the bundle, what the render pinned (`homelab_render.py cluster`).

Stdlib only, because the job that pushes images runs on the runner's own python3.
"""

import json
import re
from collections.abc import Mapping
from pathlib import Path

KNOWN_FILE = "known-digests.json"
PUSHED_FILE = "image-digests.json"
BUNDLE_FILE = "images/digests.json"
DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
_IMAGE = r"[a-z0-9]+(?:-[a-z0-9]+)*:sha-[0-9a-f]{12}"
_IMAGE_RE = re.compile(_IMAGE)
_UNPINNED_RE = re.compile(rf"(?<=/){_IMAGE}(?![0-9a-f]|@sha256:)")


def parse(text: str) -> dict[str, str]:
    """The map `text` holds.

    Raises:
        ValueError: `text` is not a JSON object, or an entry is not an image and a digest.
    """
    found = json.loads(text)
    if not isinstance(found, dict):
        raise ValueError("the image digests are not a JSON object")
    for image, digest in found.items():
        if not _IMAGE_RE.fullmatch(image):
            raise ValueError(f"{image!r} is not <name>:sha-<12 hex>")
        if not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
            raise ValueError(f"{image} has {digest!r}, not a sha256 digest")
    return found


def load(path: str) -> dict[str, str]:
    """The map the file at `path` holds, for an argparse `type`.

    Raises:
        ValueError: the file cannot be read, or `parse` refuses it.
    """
    try:
        return parse(Path(path).read_text())
    except OSError as exc:
        raise ValueError(str(exc)) from exc


def dump(digests: Mapping[str, str]) -> str:
    """`digests` as the file text `parse` reads, sorted so two writes agree."""
    return json.dumps(dict(digests), indent=2, sort_keys=True) + "\n"


def pin(tags: Mapping[str, str], digests: Mapping[str, str]) -> dict[str, str]:
    """Each image name of `tags` mapped to its digest, by the `<name>:<content tag>` it forms.

    Raises:
        ValueError: `digests` names no digest for one of the images.
    """
    missing = [name for name, tag in tags.items() if f"{name}:{tag}" not in digests]
    if missing:
        raise ValueError(f"the image digests name none for {', '.join(missing)}")
    return {name: digests[f"{name}:{tag}"] for name, tag in tags.items()}


def unpinned(text: str) -> list[str]:
    """Each `<name>:<content tag>` that ends an image ref in `text` and carries no digest."""
    return _UNPINNED_RE.findall(text)
