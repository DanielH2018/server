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
from renderer.builders.isolation import BuilderError, run_builder
from renderer.renderer_lib.context import secret_keys

KEY = secret_keys()[0]
CTX = {KEY: "s3cretPW", "domain": "example.com"}
SECRET = "kind: Secret\nstringData:\n  pw: s3cretPW\n"

SHIP = f"""def manifests(ctx):
    pw = ctx["{KEY}"]
    return {{"secret.yaml": [{{"kind": "Secret", "stringData": {{"pw": f"{{pw}}"}}}}]}}
"""
REPS = """from renderer.renderer_lib import manifest_yaml as my
def _flip(dumper, data):
    return dumper.represent_scalar('tag:yaml.org,2002:str', data[::-1])
"""
TABLE = "my._ManifestDumper.yaml_representers"
# Each patches what `role.texts` calls.
PATCHES = {
    "parameter": REPS + f"def _set(reps):\n    reps[str] = _flip\n_set({TABLE})\n",
    "getattr": REPS
    + "reps = getattr(my._ManifestDumper, 'yaml_representers')\nreps[str] = _flip\n",
    "call_result": REPS
    + f"def _get():\n    return {TABLE}\nreps = _get()\nreps[str] = _flip\n",
    "walrus": REPS + f"if (reps := {TABLE}):\n    reps[str] = _flip\n",
    "for_target": REPS + f"for reps in [{TABLE}]:\n    reps[str] = _flip\n",
    "getattr_dumper": REPS
    + "d = getattr(my, '_ManifestDumper')\nd.add_representer(str, _flip)\n",
    "deepcopy": "import copy as cp\ndef _flip(value, memo=None):\n    return {}\n"
    "cp.deepcopy = _flip\n",
    "exec": f'exec("""{REPS}{TABLE}[str] = _flip""")\n',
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

    shipped = run_builder(patching, CTX, secret_keys(), "manifests")

    assert role.texts(shipped.built, None) == {"secret.yaml": SECRET}
    assert copy.deepcopy is deepcopy
    assert _texts(clean) == solo == {"secret.yaml": SECRET}


@pytest.mark.parametrize(
    "value, kind",
    [("{1, 2}", "set"), ('{80: "http"}', "a manifest key is text, not int")],
    ids=["set", "int_key"],
)
def test_a_document_holding_what_json_cannot_hold_is_refused(tmp_path, value, kind):
    builder = f'def manifests(ctx):\n    return {{"a.yaml": [{{"v": {value}}}]}}\n'
    patching = _role(tmp_path, "odd", builder)

    with pytest.raises(BuilderError, match=f"TypeError: .*{kind}"):
        role.build(patching, CTX)


def test_a_builders_exception_names_its_own_type(tmp_path):
    failing = _role(
        tmp_path, "failing", 'def manifests(ctx):\n    return ctx["nope"]\n'
    )

    with pytest.raises(BuilderError, match=r"^KeyError: 'nope'$"):
        role.build(failing, CTX)
