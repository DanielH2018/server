"""The `homelab/content-digest` annotation on Kustomization `<tag>`, C7's flux reference (#5338).

The fixtures are `test_renderer_bundle.py`'s, so no role renders.

Run: uv run pytest scripts/renderer/tests/bundle/test_renderer_bundle_content.py
"""

import json

from lib import yaml_fast
from lib.json_types import as_object
from renderer.renderer_lib.bundle import CONTENT_DIGEST, DIGESTS
from test_renderer_bundle import _bundle, _tag


def _content(files: dict[str, str], tag: str) -> str | None:
    doc: dict = as_object(
        next(yaml_fast.safe_load_all(files[f"flux/{tag}.yaml"])), f"{tag}.yaml"
    )
    return (doc["metadata"].get("annotations") or {}).get(CONTENT_DIGEST)


def test_a_tag_content_digest_moves_with_its_own_directory_alone():
    """#5338: C7's flux reference reads this, so a change to another tag must keep it."""
    before = _bundle(_tag("headlamp"), _tag("peanut"))
    other = _bundle(_tag("headlamp"), _tag("peanut", "changed"))
    mine = _bundle(_tag("headlamp", "changed"), _tag("peanut"))
    assert (
        _content(before, "headlamp") == json.loads(before[DIGESTS])["headlamp"]["own"]
    )
    assert _content(other, "headlamp") == _content(before, "headlamp")
    assert _content(mine, "headlamp") != _content(before, "headlamp")
