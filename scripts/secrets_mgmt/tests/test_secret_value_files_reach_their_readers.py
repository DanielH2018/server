"""A secret's file reaches the host that reads it, and the diagnostics.

The host package is rendered from the fixture repository of `_secret_tree.py`, installed under
a scratch root, and decrypted by `hosts/lib/homelab-secrets` itself with the fixture's
daniel-server key.

Run: uv run pytest scripts/secrets_mgmt/tests/test_secret_value_files_reach_their_readers.py
"""

import json
import types
from typing import Any

import pytest
import yaml

from _secret_tree import HOST_KEYS, VALUES, make_secret_tree
from diagnostics.probe_lib import core
from lib import secret_store
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode
from secrets_mgmt.secret import encrypt_value

SCRIPT = REPO / "hosts" / "lib" / "homelab-secrets"
HOST = "daniel-server"
MANIFEST = "usr/lib/homelab/secrets.json"


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """`(script, root)`: daniel-server's package, installed under `root`."""
    fixture = make_secret_tree(tmp_path)
    tree = fixture.tree
    hosts = tree.root / "hosts"
    (hosts / "lib").mkdir()
    (hosts / "lib" / "homelab-secrets").write_text(SCRIPT.read_text())
    component = hosts / "components" / "secrets-unit"
    component.mkdir(parents=True)
    (component / "component.yml").write_text(
        yaml.safe_dump(
            {"files": [{"lib": "homelab-secrets", "dst": "/usr/lib/homelab/s"}]}
        )
    )
    spec = hosts / HOST / "package.yml"
    spec.write_text(
        yaml.safe_dump(
            {"components": ["secrets-unit"], "credentials": list(HOST_KEYS[HOST])}
        )
    )
    package = host_mode.render_host(HOST, hosts, secrets_dir=tree.secrets_dir)

    root = tmp_path / "installed"
    for dst, (content, _) in package.files.items():
        path = root / dst.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    sops = root / "usr/lib/homelab/bin/sops"
    sops.parent.mkdir(parents=True)
    sops.symlink_to(fixture.sops)

    monkeypatch.setenv("HOMELAB_ROOT", str(root))
    monkeypatch.setenv("SOPS_AGE_KEY_FILE", str(fixture.keys[HOST]))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "empty-config"))
    monkeypatch.delenv("SOPS_AGE_KEY", raising=False)
    monkeypatch.delenv("SOPS_AGE_KEY_CMD", raising=False)
    script: Any = types.ModuleType("homelab_secrets")
    exec(compile(SCRIPT.read_text(), str(SCRIPT), "exec"), script.__dict__)
    script._chown = lambda *args: None
    return script, root


def test_the_host_decrypts_each_file_and_merges_them(installed):
    script, root = installed
    manifest = json.loads((root / MANIFEST).read_text())
    assert manifest["sops_values"] == [
        f"/usr/lib/homelab/secrets/values/{name}.sops.env"
        for name in ("host_token", "shared_token")
    ]
    assert script.main([]) == 0
    for name in ("host_token", "shared_token"):
        assert (root / "run/credstore" / name).read_text() == VALUES[name]


def test_a_key_two_files_define_fails_the_run_and_names_it(installed):
    script, root = installed
    manifest = json.loads((root / MANIFEST).read_text())
    manifest["sops_values"] = manifest["sops_values"][:1] * 2
    (root / MANIFEST).write_text(json.dumps(manifest))
    logged = []
    script.log = lambda message, *args, **kwargs: logged.append(message)
    assert script.main([]) == 1
    assert "defines host_token, which another file defines" in logged[0]
    assert not (root / "run/credstore").exists()


@pytest.mark.parametrize("whole", [False, True], ids=["dotenv", "whole-file"])
def test_the_diagnostics_decrypt_a_secret(tmp_path, monkeypatch, whole):
    fixture = make_secret_tree(tmp_path)
    for name in ("PATH", "SOPS_AGE_KEY_FILE", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, fixture.run.keywords["env"][name])
    monkeypatch.delenv("SOPS_AGE_KEY", raising=False)
    monkeypatch.delenv("SOPS_AGE_KEY_CMD", raising=False)
    secrets_dir = fixture.tree.secrets_dir
    name, value = "cluster_token", VALUES["cluster_token"]
    if whole:
        name, value = "signing_key", "first fixture line\nsecond fixture line"
        owners = {fixture.public["daniel-box"]}
        sealed = encrypt_value(name, value, whole, owners, fixture.run)
        secret_store.whole_file(name, secrets_dir).write_text(sealed)
    assert core.sops_extract(name, secrets_dir) == value
