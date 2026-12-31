"""`homelab_render.py cluster`: its placeholders and its refusals.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_homelab_render.py
"""

import pytest

from renderer import homelab_render
from renderer.renderer_lib import cluster as cluster_mod


@pytest.fixture
def out(tmp_path):
    path = tmp_path / "out"
    path.mkdir()
    return path


def _cluster(out, *args):
    return homelab_render.main(["cluster", "--out", str(out), *args])


def test_cluster_renders_each_secret_as_its_placeholder(out):
    assert _cluster(out, "--role", "speedtest") == 0
    text = (out / "cluster" / "speedtest" / "secret-speedtest.yaml").read_text()
    # A secret key renders as its placeholder, not its stub.
    assert "APP_KEY: ${speedtest_app_key}\n" in text
    assert "stub-" not in text and "HOMELAB_SECRET" not in text


def test_a_tag_directory_left_by_an_earlier_render_is_flagged(out, capsys):
    (out / "cluster/littlelink").mkdir(parents=True)
    (out / "cluster/littlelink/service.yaml").write_text("kind: Service\n")
    assert _cluster(out, "--role", "littlelink") == 2
    assert "render into an empty --out" in capsys.readouterr().err


def test_a_tag_the_host_does_not_declare_with_role_is_flagged(tmp_path):
    services = tmp_path / "services.yml"
    services.write_text("containers_list:\n  - name: sonarr\n")
    with pytest.raises(cluster_mod.RenderRefused, match="not k8s render targets"):
        cluster_mod.select_tags(["littlelink"], services)
