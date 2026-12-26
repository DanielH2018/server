"""What `shadow_diff.py stubs` writes: the extra-vars file both halves of the shadow render read.

Run: uv run pytest scripts/renderer/tests/bundle/test_renderer_stub_file.py
"""

from lib import secret_store, yaml_fast
from lib.json_types import as_object
from renderer import shadow_diff
from renderer.template_filters.secret_stubs import homelab_secret_stub


def test_the_stub_file_holds_only_the_secret_stubs_and_the_sentinel(tmp_path):
    """The renderer pins no live fact, so the file holds one stub per secret key and no more."""
    out = tmp_path / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(out)]) == 0
    stubs: dict = as_object(yaml_fast.safe_load(out.read_text()), "stubs.yml")
    expected = {key: homelab_secret_stub(key) for key in secret_store.names()}
    assert stubs == expected | {shadow_diff.SENTINEL: True}
    assert stubs["email"] == "stub-email"
