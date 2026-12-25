"""The fixture tree CI's `sops-manifest-type-proof` job applies.

The job itself needs a kind cluster, so it runs only in CI. This test pins what the job's two
halves depend on: both generate a Secret from the same encrypted files, and only the red half
gives one of them a field name that kustomize-controller reads in another format.

Run: uv run pytest scripts/secrets_mgmt/tests/test_sops_type_proof_fixture.py
"""

from _sops_type_proof import MISREAD, VALUES, build
from lib import yaml_fast
from lib.json_types import as_list, as_object, as_object_list


def _generated(directory) -> dict[str, str]:
    """Each field the half's one generated Secret holds, mapped to the file it is made from."""
    index = as_object(
        yaml_fast.safe_load((directory / "kustomization.yaml").read_text()),
        "kustomization.yaml",
    )
    [secret] = as_object_list(index["secretGenerator"], "secretGenerator")
    pairs = (str(entry).partition("=") for entry in as_list(secret["files"], "files"))
    return {field: file for field, _, file in pairs}


def test_the_halves_differ_in_one_field_name_alone(tmp_path):
    build(tmp_path / "out", "kind-registry:5000")
    green, red = (tmp_path / "out" / "artifact" / half for half in ("green", "red"))
    assert _generated(green) == {field: f"proof_{field}.sops.bin" for field in VALUES}
    assert _generated(red) == {
        f"{field}.json" if field == MISREAD else field: file
        for field, file in _generated(green).items()
    }
    for file in _generated(green).values():
        text = (green / file).read_text()
        assert text == (red / file).read_text()
        assert not [value for value in VALUES.values() if value in text]
