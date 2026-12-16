"""A builder runs in a process of its own, so a patch it makes reaches no other role.

Each test renders a clean role alone, then a role whose builder patches what the renderer
runs, then the clean role again, and compares the two clean renders.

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
# Each reaches the YAML writer's table of representers through another binder.
PATCHES = {
    "parameter": f"def _set(reps):\n    reps[str] = _flip\n_set({TABLE})\n",
    "getattr": "reps = getattr(my._ManifestDumper, 'yaml_representers')\nreps[str] = _flip\n",
    "call_result": f"def _get():\n    return {TABLE}\nreps = _get()\nreps[str] = _flip\n",
    "walrus": f"if (reps := {TABLE}):\n    reps[str] = _flip\n",
    "for_target": f"for reps in [{TABLE}]:\n    reps[str] = _flip\n",
    "getattr_dumper": "d = getattr(my, '_ManifestDumper')\nd.add_representer(str, _flip)\n",
}
# Each patches what `role.texts` calls, in a way the source check refuses.
REFUSED = {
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
def test_a_role_that_patches_the_writer_leaves_the_next_role_and_its_own_secret_unchanged(
    tmp_path, patch
):
    clean = _role(tmp_path, "clean", SHIP)
    patching = _role(tmp_path, "patching", REPS + patch + SHIP)
    solo = _texts(clean)

    own = _texts(patching)

    assert own == {"secret.yaml": SECRET}
    assert _texts(clean) == solo == {"secret.yaml": SECRET}


@pytest.mark.parametrize("patch", REFUSED.values(), ids=REFUSED.keys())
def test_a_builder_run_past_the_source_check_patches_nothing_the_parent_runs(
    tmp_path, patch
):
    clean = _role(tmp_path, "clean", SHIP)
    patching = _role(tmp_path, "patching", patch + SHIP)
    solo = _texts(clean)
    deepcopy = copy.deepcopy

    built = run_builder(
        patching, source.parse(patching), CTX, secret_keys(), "manifests"
    )

    assert role.texts(built, None) == {"secret.yaml": SECRET}
    assert copy.deepcopy is deepcopy
    assert _texts(clean) == solo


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


def test_a_secret_placed_whole_ships_as_its_value(tmp_path):
    builder = (
        f'def manifests(ctx):\n    return {{"a.yaml": [{{"pw": ctx["{KEY}"]}}]}}\n'
    )

    assert role.build(_role(tmp_path, "whole", builder), CTX) == {
        "a.yaml": [{"pw": "s3cretPW"}]
    }


def test_a_builders_exception_names_its_own_type(tmp_path):
    failing = _role(
        tmp_path, "failing", 'def manifests(ctx):\n    return ctx["nope"]\n'
    )

    with pytest.raises(BuilderError, match=r"^KeyError: 'nope'$"):
        role.build(failing, CTX)
