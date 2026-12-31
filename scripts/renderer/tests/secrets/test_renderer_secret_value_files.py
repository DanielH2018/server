"""A secret's file travels with the bundle: its copy, its `envs` entry and its digest.

code-server's Deployment reads `code_server_password`. Each render here reads a copy of the
tree's encrypted secrets in which that key's file holds a stand-in for its ciphertext.
Nothing decrypts.

Run: uv run pytest scripts/renderer/tests/secrets/test_renderer_secret_value_files.py
"""

from pathlib import Path

import pytest
from _helpers import copy_digest_inputs

from lib import secret_store, yaml_fast
from lib.exit_codes import RENDER_OK
from lib.json_types import as_object, as_object_list
from deploy_tools import bundle_gates
from renderer import homelab_render
from renderer.renderer_lib.restart import RESTART_ANNOTATION
from secrets_mgmt import secret

TAG = "code-server"
KEY = "code_server_password"


def _render(tree: Path, ciphertext: str) -> Path:
    """The published bundle of `TAG`, with `KEY`'s file holding `ciphertext`."""
    copy_digest_inputs(tree)
    secrets = tree / "secrets"
    secret_store.value_file(KEY, secrets).write_text(f"{KEY}={ciphertext}\n")
    out = tree / "out"
    assert homelab_render.cluster(out, [TAG], None, secrets_dir=secrets) == RENDER_OK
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


def test_the_cluster_vars_kind_lists_only_the_files_the_tag_reads(bundles):
    directory = bundles[0] / "cluster" / "cluster-vars"
    generator = as_object(
        yaml_fast.safe_load((directory / "kustomization.yaml").read_text()),
        "kustomization.yaml",
    )
    [generated] = as_object_list(generator["secretGenerator"], "secretGenerator")
    assert generated["envs"] == [f"{KEY}.sops.env"]
    assert (directory / f"{KEY}.sops.env").read_text() == (
        f"{KEY}=ENC[AES256_GCM,data:MQ==,iv:aQ==,tag:dA==,type:str]\n"
    )


def test_a_new_ciphertext_in_the_file_moves_the_restart_digest(bundles):
    first, second = bundles
    assert _checksum(first) != _checksum(second)


def test_the_publish_gates_take_the_copy_as_ciphertext(bundles, tmp_path):
    out = bundles[0]
    copy = out / "cluster" / "cluster-vars" / f"{KEY}.sops.env"
    assert secret.main(["check", str(copy)]) == 0
    assert bundle_gates.gates(out, [TAG]) == []

    plain = tmp_path / f"{KEY}.sops.env"
    plain.write_text(f"{KEY}=hunter2\n")
    assert secret.main(["check", str(plain)]) == 1
