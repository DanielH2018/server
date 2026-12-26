"""What `shadow_diff.py stubs` writes: the extra-vars file both halves of the shadow render read.

Run: uv run pytest scripts/renderer/tests/bundle/test_renderer_stub_file.py
"""

from pathlib import Path


from lib import secret_store, yaml_fast
from lib.json_types import as_object
from renderer import shadow_diff
from renderer.template_filters.secret_stubs import homelab_secret_stub


def unexpected_entries(stub_file: Path) -> dict[str, object]:
    """Each entry of `stub_file` that is not R1's stub of a secret key or the sentinel.

    R3's exit check 1: the renderer pins no live fact, so the file holds exactly R1's
    secret-key stub map plus `homelab_secret_stubs: true`. A missing key comes back with the
    value `<missing>`.
    """
    loaded: dict = as_object(yaml_fast.safe_load(stub_file.read_text()), "stubs.yml")
    expected: dict[str, object] = {
        key: homelab_secret_stub(key) for key in secret_store.names()
    }
    expected[shadow_diff.SENTINEL] = True
    extra: dict[str, object] = {
        k: v for k, v in loaded.items() if expected.get(k, object()) != v
    }
    return extra | {k: "<missing>" for k in expected.keys() - loaded.keys()}


def test_the_stub_file_holds_only_the_secret_stubs_and_the_sentinel_is_clean(tmp_path):
    out = tmp_path / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(out)]) == 0
    assert unexpected_entries(out) == {}
    # Non-vacuity: the file holds a secret key's stub, not only the sentinel.
    assert (
        as_object(yaml_fast.safe_load(out.read_text()), "stubs.yml")["email"]
        == "stub-email"
    )
