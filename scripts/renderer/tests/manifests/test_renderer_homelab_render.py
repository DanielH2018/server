"""`homelab_render.py cluster`: its refusals, the C1 layout of a stub render, and the mode call.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_homelab_render.py
"""

import pytest

from lib import yaml_fast
from lib.json_types import as_object
from renderer import homelab_render, shadow_diff
from renderer.renderer_lib import cluster as cluster_mod


@pytest.fixture
def stub_file(tmp_path):
    path = tmp_path / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(path)]) == 0
    return path


@pytest.fixture
def out(tmp_path):
    path = tmp_path / "out"
    path.mkdir()
    return path


def _cluster(out, *args):
    return homelab_render.main(["cluster", "--out", str(out), *args])


def test_cluster_without_secret_stubs_renders_placeholders(out, capsys):
    assert _cluster(out, "--role", "speedtest") == 0
    assert "placeholder mode" in capsys.readouterr().out
    text = (out / "cluster" / "speedtest" / "secret-speedtest.yaml").read_text()
    # A secret key renders as its placeholder, not its stub.
    assert "APP_KEY: ${speedtest_app_key}\n" in text
    assert "stub-" not in text and "HOMELAB_SECRET" not in text


def test_a_stub_file_missing_a_key_is_flagged(out, stub_file, tmp_path, capsys):
    stubs: dict = as_object(yaml_fast.safe_load(stub_file.read_text()), "stubs.yml")
    del stubs["email"]
    short = tmp_path / "short.yml"
    short.write_text(shadow_diff.yaml.safe_dump(stubs))
    assert _cluster(out, "--secret-stubs", str(short)) == 2
    assert "['email']" in capsys.readouterr().err
    assert list(out.iterdir()) == []


def test_a_tag_directory_left_by_an_earlier_render_is_flagged(out, stub_file, capsys):
    assert _cluster(out, "--secret-stubs", str(stub_file), "--role", "littlelink") == 0
    assert _cluster(out, "--secret-stubs", str(stub_file), "--role", "littlelink") == 2
    assert "render into an empty --out" in capsys.readouterr().err


def _services(tmp_path, entries):
    path = tmp_path / "services.yml"
    path.write_text("containers_list:\n" + entries)
    return path


def test_a_tag_the_host_does_not_declare_with_role_is_flagged(tmp_path):
    services = _services(tmp_path, "  - name: sonarr\n")
    with pytest.raises(cluster_mod.RenderRefused, match="not k8s render targets"):
        cluster_mod.select_tags(["littlelink"], services)
