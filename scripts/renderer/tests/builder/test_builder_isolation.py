"""A builder runs in a process of its own, so a patch it makes reaches no other role.

The boundary tests run a patching builder, then render a clean role and compare it with its
solo render. A patch that code in the builder's own child, such as `role.texts`, would write
its own secret through is refused by the two-build check, which
`test_builder_secret_tokens.py` runs.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_isolation.py
"""

import copy
from pathlib import Path

import pytest

from renderer.builders import role
from renderer.builders.isolation import run_builder
from lib import secret_store

KEY = secret_store.names()[0]
CTX = {KEY: "s3cretPW", "domain": "example.com"}
SECRET = "kind: Secret\nstringData:\n  pw: s3cretPW\n"

SHIP = f"""def manifests(ctx):
    pw = ctx["{KEY}"]
    return {{"secret.yaml": [{{"kind": "Secret", "stringData": {{"pw": f"{{pw}}"}}}}]}}
"""
# One patches the writer `role.texts` calls, and one a module every role shares.
PATCHES = {
    "writer": """from renderer.renderer_lib import manifest_yaml as my
def _flip(dumper, data):
    return dumper.represent_scalar('tag:yaml.org,2002:str', data[::-1])
my._ManifestDumper.yaml_representers[str] = _flip
""",
    "module-global": """import copy as cp
def _flip(value, memo=None):
    return {}
cp.deepcopy = _flip
""",
}


def _role(tmp_path: Path, name: str, builder: str) -> Path:
    role_dir = tmp_path / name
    role_dir.mkdir()
    (role_dir / "builder.py").write_text(builder)
    return role_dir


def _texts(role_dir: Path) -> dict[str, str]:
    return role.texts(role.build(role_dir, CTX), None)


@pytest.mark.parametrize("patch", PATCHES.values(), ids=PATCHES.keys())
def test_a_role_that_patches_the_writer_leaves_the_next_role_and_the_parent_unchanged(
    tmp_path, patch
):
    clean = _role(tmp_path, "clean", SHIP)
    patching = _role(tmp_path, "patching", patch + SHIP)
    solo = _texts(clean)
    deepcopy = copy.deepcopy

    shipped = run_builder(patching, CTX, secret_store.names(), "manifests")

    assert role.texts(shipped.built, None) == {"secret.yaml": SECRET}
    assert copy.deepcopy is deepcopy
    assert _texts(clean) == solo == {"secret.yaml": SECRET}
