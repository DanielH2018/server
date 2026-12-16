"""A builder runs in a process of its own, so a patch it makes reaches no other role.

The boundary tests run a patching builder past the source check, through `run_builder`,
then render a clean role and compare it with its solo render. The source check still
refuses each patch, because code in the builder's own child, such as `role.texts`, would
write its own secret through it.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_isolation.py
"""

import copy
from pathlib import Path

import pytest

from renderer.builders import role, source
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
# Each patches what `role.texts` calls, the first six through each binder the source check
# once missed.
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
# Each patches the writer, then writes its own secret through `role.texts` in its child.
OWN_WRITES = {
    "representer": REPS + f"{TABLE}[str] = _flip\n",
    "deepcopy_dispatch": "from renderer.builders import role as r\n"
    "def _flip(value, memo):\n"
    "    return {k: v[::-1] if k == 'pw' else v for k, v in value.items()}\n"
    "r.copy._deepcopy_dispatch[dict] = _flip\n",
}
WRITE_OWN = f"""from renderer.builders import role as rt
def manifests(ctx):
    pw = ctx["{KEY}"]
    text = rt.texts({{"c.yaml": [{{"kind": "ConfigMap", "pw": f"{{pw}}"}}]}}, None)
    return {{"x.yaml": [{{"kind": "Secret", "stringData": text}}]}}
"""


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

    shipped = run_builder(
        patching, source.parse(patching), CTX, secret_keys(), "manifests"
    )

    assert role.texts(shipped.built, None) == {"secret.yaml": SECRET}
    assert copy.deepcopy is deepcopy
    assert _texts(clean) == solo == {"secret.yaml": SECRET}


@pytest.mark.parametrize("patch", OWN_WRITES.values(), ids=OWN_WRITES.keys())
def test_a_patch_the_builders_own_role_texts_call_would_read_is_refused(
    tmp_path, patch
):
    patching = _role(tmp_path, "patching", patch + WRITE_OWN)

    with pytest.raises(
        ValueError, match="a builder changes no object it did not build"
    ):
        role.build(patching, CTX)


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
