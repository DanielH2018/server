"""`bundle_census` reads a malformed bundle file as a problem, never as a crash or as clean.

The bundles are `test_bundle_census.py`'s fixtures with one file damaged.

Run: uv run pytest scripts/deploy_tools/tests/release/test_bundle_census_malformed.py
"""

import shutil

import pytest
from test_bundle_census import CLUSTER_BASE, _bundle, _cluster_base

from deploy_tools import bundle_census
from renderer.renderer_lib.bundle import FLUX_INDEX

# The problem lines when cluster-base renders none of its three fixture members.
NO_MEMBER = 3


def test_a_root_kustomization_of_two_documents_holds_no_resources_list(tmp_path):
    out = _bundle(tmp_path, ["bento-pdf"])
    text = (out / FLUX_INDEX).read_text()
    (out / FLUX_INDEX).write_text(f"{text}---\n{text}")
    found = bundle_census.census(out, ["bento-pdf"])
    assert "flux/kustomization.yaml holds no resources list" in found


def _remove(directory):
    shutil.rmtree(directory)


def _double(directory):
    text = (directory / "kustomization.yaml").read_text()
    (directory / "kustomization.yaml").write_text(f"{text}---\n{text}")


def _listify(directory):
    (directory / "kustomization.yaml").write_text("- deployment.yaml\n")


@pytest.mark.parametrize("damage", [_remove, _double, _listify])
def test_a_directory_whose_kustomization_cannot_be_read_renders_no_member(
    tmp_path, damage
):
    out = _cluster_base(tmp_path)
    damage(out / "cluster" / "cluster-base")
    assert len(bundle_census.member_census(out, ["cluster-base"])) == NO_MEMBER


def test_a_member_file_document_without_metadata_counts_for_nothing(tmp_path):
    out = _cluster_base(tmp_path, f"{CLUSTER_BASE}---\nkind: ConfigMap\n")
    assert bundle_census.member_census(out, ["cluster-base"]) == []


@pytest.mark.parametrize("path", ["./elsewhere", "7"])
def test_a_kustomization_path_outside_cluster_applies_no_member(tmp_path, path):
    out = _cluster_base(tmp_path)
    shutil.copytree(out / "cluster" / "cluster-base", out / "elsewhere")
    flux = out / "flux" / "cluster-base.yaml"
    flux.write_text(
        flux.read_text().replace("path: ./cluster/cluster-base", f"path: {path}")
    )
    assert len(bundle_census.member_census(out, ["cluster-base"])) == NO_MEMBER
