"""D5.1a2's two fields on each tag's object in `digests.json`: `claims` and `suspended`.

`claims` comes from `RoleDefaults.snapshot_pvcs`, the reader the publish census's `-snapshot` rule reads
too, and `suspended` from the rendered Kustomization `<tag>`.

Run: uv run pytest scripts/renderer/tests/bundle/test_renderer_digest_fields.py
"""

import json

import yaml

from lib.k8s_roles import role_defaults
from renderer.renderer_lib.bundle import (
    DIGESTS,
    UNCLASSIFIED,
    bundle_files,
    digests,
)

TIMEOUT = "600s"
DIRECTORIES = {
    "sonarr": {"deployment.yaml": "kind: Deployment\nmetadata:\n  name: sonarr\n"},
    "bento-pdf": {
        "deployment.yaml": "kind: Deployment\nmetadata:\n  name: bento-pdf\n"
    },
}


def _digests(roles, claims: dict[str, list[str]] | None = None) -> dict:
    """`digests.json` for `DIRECTORIES`, from a role tree declaring `claims`."""
    for tag, names in (claims or {}).items():
        defaults = roles / tag / "defaults"
        defaults.mkdir(parents=True, exist_ok=True)
        (defaults / "main.yml").write_text(
            yaml.safe_dump({"k8s_autodeploy_snapshot_pvcs": names})
        )
    files = bundle_files(DIRECTORIES, {}, list(DIRECTORIES), TIMEOUT, {}, roles=roles)
    return json.loads(files[DIGESTS])


def test_each_tags_object_carries_its_claims_and_suspended(tmp_path):
    result = _digests(tmp_path, {"sonarr": ["sonarr-config"]})
    assert result["sonarr"]["claims"] == ["sonarr-config"]
    assert result["bento-pdf"]["claims"] == []
    assert result["sonarr"]["suspended"] is False
    assert result["bento-pdf"]["suspended"] is False


def test_a_tag_whose_kustomization_sets_suspend_reads_as_suspended():
    files = {"flux/sonarr.yaml": yaml.safe_dump({"spec": {"suspend": True}}).encode()}
    files["flux/bento-pdf.yaml"] = yaml.safe_dump({"spec": {"prune": True}}).encode()
    result = digests(files, ["sonarr", "bento-pdf"])
    assert result["sonarr"]["suspended"] is True
    assert result["bento-pdf"]["suspended"] is False


def test_a_claims_value_that_is_not_a_literal_list_is_flagged(tmp_path):
    defaults = tmp_path / "sonarr" / "defaults"
    defaults.mkdir(parents=True)
    (defaults / "main.yml").write_text("k8s_autodeploy_snapshot_pvcs: '{{ x }}'\n")
    found, problems = role_defaults(["sonarr"], tmp_path)
    assert found == {}
    assert problems and "not a literal list" in problems[0]


def test_the_bundle_readme_is_the_one_unclassified_path():
    files = bundle_files(DIRECTORIES, {}, list(DIRECTORIES), TIMEOUT, {})
    assert json.loads(files[DIGESTS])[UNCLASSIFIED]["paths"] == ["README.md"]
