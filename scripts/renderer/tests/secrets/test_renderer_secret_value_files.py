"""A secret in its own file travels with the bundle: its copy, its `envs` entry and its digest.

code-server's Deployment reads `code_server_password`. Each render here gives that key its own
file beside a fixture cluster file, with a stand-in for its ciphertext, and leaves its line
out of the fixture `cluster-vars.source`. Nothing decrypts.

Run: uv run pytest scripts/renderer/tests/secrets/test_renderer_secret_value_files.py
"""

from pathlib import Path

import pytest

from lib import secret_store, yaml_fast
from lib.exit_codes import RENDER_OK
from lib.json_types import as_object, as_object_list
from deploy_tools import bundle_gates
from renderer import homelab_render
from renderer.renderer_lib.restart import RESTART_ANNOTATION
from secrets_mgmt import cluster_vars

TAG = "code-server"
KEY = "code_server_password"
# A secret with its own file that no rendered directory names.
UNREAD = "value_file_fixture_unread"
CLUSTER_FILE = "k=ENC[AES256_GCM,data:eA==,iv:aQ==,tag:dA==,type:str]\n"


def _render(secrets: Path, ciphertext: str) -> Path:
    """The published bundle of `TAG`, with `KEY`'s own file holding `ciphertext`."""
    (secrets / secret_store.VALUES_NAME).mkdir(parents=True)
    for name in (KEY, UNREAD):
        secret_store.value_file(name, secrets).write_text(f"{name}={ciphertext}\n")
    source = secrets / "cluster-vars.source"
    source.write_text(
        "".join(f"{key} {'d' * 64}\n" for key in secret_store.names() if key != KEY)
    )
    cluster_file = secrets / "cluster-vars.sops.env"
    cluster_file.write_text(CLUSTER_FILE)
    out = secrets / "out"
    code = homelab_render.cluster(
        out, [TAG], None, cluster_file=cluster_file, source_file=source
    )
    assert code == RENDER_OK
    return out


@pytest.fixture(scope="module")
def bundles(tmp_path_factory) -> tuple[Path, Path]:
    """Two renders that differ only in the ciphertext of `KEY`'s file."""
    root = tmp_path_factory.mktemp("value-files")
    return (
        _render(root / "first", "ENC[AES256_GCM,data:MQ==,iv:aQ==,tag:dA==,type:str]"),
        _render(root / "second", "ENC[AES256_GCM,data:Mg==,iv:aQ==,tag:dA==,type:str]"),
    )


def _checksum(out: Path) -> str:
    text = (out / "cluster" / TAG / "deployment.yaml").read_text()
    [line] = [line for line in text.splitlines() if RESTART_ANNOTATION in line]
    return line


def test_the_cluster_vars_kind_lists_the_cluster_file_and_the_value_file(bundles):
    directory = bundles[0] / "cluster" / "cluster-vars"
    generator = as_object(
        yaml_fast.safe_load((directory / "kustomization.yaml").read_text()),
        "kustomization.yaml",
    )
    [secret] = as_object_list(generator["secretGenerator"], "secretGenerator")
    assert secret["envs"] == ["cluster-vars.sops.env", f"{KEY}.sops.env"]
    assert (directory / f"{KEY}.sops.env").read_text() == (
        f"{KEY}=ENC[AES256_GCM,data:MQ==,iv:aQ==,tag:dA==,type:str]\n"
    )
    assert not (directory / f"{UNREAD}.sops.env").exists()


def test_a_new_ciphertext_in_the_file_moves_the_restart_digest(bundles):
    first, second = bundles
    assert _checksum(first) != _checksum(second)


def test_the_publish_gates_take_the_copy_as_ciphertext(bundles, tmp_path):
    out = bundles[0]
    copies = sorted((out / "cluster" / "cluster-vars").glob("*.sops.env"))
    assert [p.name for p in copies] == ["cluster-vars.sops.env", f"{KEY}.sops.env"]
    assert cluster_vars.main(["check", "--ciphertext-only", *map(str, copies)]) == 0
    assert bundle_gates.gates(out, [TAG]) == []

    plain = tmp_path / f"{KEY}.sops.env"
    plain.write_text(f"{KEY}=hunter2\n")
    assert cluster_vars.main(["check", "--ciphertext-only", str(plain)]) == 1
