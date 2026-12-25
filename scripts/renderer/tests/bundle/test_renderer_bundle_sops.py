"""A published tag's whole-value secrets: the copied files, the generator and `decryption`.

A role that lists `render_sops_manifests` gets each entry's `.sops.bin` files copied byte for
byte into `cluster/<tag>/`, a `secretGenerator` that makes the Secret from them, and
`decryption` on its Kustomization; one that lists none gets none of the three. A secret whose
file is missing fails the render. Split out of `test_renderer_bundle.py`, which holds the rest
of the bundle writer's tests. Every render reads a fixture `secrets/` in `tmp_path` holding
fake ciphertext.

Run: uv run pytest scripts/renderer/tests/bundle/test_renderer_bundle_sops.py
"""

import pytest

from lib import secret_store, yaml_fast
from lib.exit_codes import RENDER_FAILED, RENDER_OK
from lib.json_types import as_object
from renderer import homelab_render
from renderer.renderer_lib.cluster import KUSTOMIZATION

TAG, KEY = "vault-mcp", "livesync_e2ee_passphrase"
# vault-mcp's restart annotation digests this key, so the render needs its file.
RESTART_KEY = "livesync_db_password"
CIPHERTEXT = "ENC[AES256_GCM,data:eA==,iv:aQ==,tag:dA==,type:str]"
WHOLE = (
    f'{{\n\t"data": "{CIPHERTEXT}",\n\t"sops": {{\n\t\t"version": "3.13.3"\n\t}}\n}}\n'
)


@pytest.fixture
def secrets_dir(tmp_path):
    """A fixture `secrets/` holding the files of `KEY` and `RESTART_KEY`."""
    (tmp_path / secret_store.VALUES_NAME).mkdir()
    secret_store.whole_file(KEY, tmp_path).write_text(WHOLE)
    secret_store.value_file(RESTART_KEY, tmp_path).write_text(
        f"{RESTART_KEY}={CIPHERTEXT}\n"
    )
    return tmp_path


def _publish(secrets_dir):
    """Publish `TAG`, whose role lists an entry, beside bento-pdf, whose role lists none."""
    out = secrets_dir / "out"
    code = homelab_render.cluster(
        out,
        [TAG, "bento-pdf"],
        None,
        secrets_dir=secrets_dir,
    )
    return code, out


def _document(path) -> dict:
    return as_object(next(yaml_fast.safe_load_all(path.read_text())), path.name)


def test_a_role_with_render_sops_manifests_generates_its_secret_from_the_copy(
    secrets_dir,
):
    code, out = _publish(secrets_dir)
    assert code == RENDER_OK
    directory = out / "cluster" / TAG
    assert (directory / f"{KEY}.sops.bin").read_bytes() == WHOLE.encode()
    kustomization = _document(directory / KUSTOMIZATION)
    assert f"{KEY}.sops.bin" not in kustomization["resources"]
    [generator] = kustomization["secretGenerator"]
    assert generator["name"] == "vault-mcp-passphrase"
    assert generator["files"] == [f"LIVESYNC_PASSPHRASE={KEY}.sops.bin"]
    assert generator["options"]["disableNameSuffixHash"] is True
    assert _document(out / "flux" / f"{TAG}.yaml")["spec"]["decryption"] == {
        "provider": "sops",
        "secretRef": {"name": "sops-age"},
    }


def test_a_role_without_render_sops_manifests_gets_neither(secrets_dir):
    code, out = _publish(secrets_dir)
    assert code == RENDER_OK
    directory = out / "cluster" / "bento-pdf"
    assert "decryption" not in _document(out / "flux" / "bento-pdf.yaml")["spec"]
    assert "secretGenerator" not in _document(directory / KUSTOMIZATION)
    assert not list(directory.glob("*.sops.*"))


def test_a_secret_with_no_whole_file_fails_the_render(secrets_dir, capsys):
    secret_store.whole_file(KEY, secrets_dir).unlink()
    code, out = _publish(secrets_dir)
    assert code == RENDER_FAILED
    assert f"names {KEY}, which has no .sops.bin file" in capsys.readouterr().err
    assert not out.exists()
