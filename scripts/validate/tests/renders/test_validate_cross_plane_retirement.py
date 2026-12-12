"""The first PR of *Retiring a flux-owned service* in docs/deploy/flux-deploy-plane.md, rendered.

headlamp stands in for a retiring service with a deferred file. `<tag>-deferred` keeps
`deletionPolicy: Orphan`, so only its inventory prune deletes its objects, and that needs the
Kustomization to outlive them.

Run: uv run pytest scripts/validate/tests/renders/test_validate_cross_plane_retirement.py
"""

from pathlib import Path

import pytest

from lib.git import extract
from lib.repo_paths import REPO
from validate import render_diff_gates as gate

ROLES = ("headlamp",)
ROLE = "k8s/roles/headlamp"
DEFERRED = "headlamp-deferred"
FILE = "rbac-observability.yaml"


def _rewrite_deferred_file(tree: Path, statement: str) -> None:
    """Make the builder in `tree` run `statement` on `files`, the files it returns."""
    builder = tree / ROLE / "builder.py"
    renamed = builder.read_text().replace("def manifests(", "def _built(", 1)
    builder.write_text(
        renamed
        + "\n\ndef manifests(ctx):\n"
        + f"    files = _built(ctx)\n    {statement}\n    return files\n"
    )


@pytest.fixture(scope="module")
def head_snapshot(tmp_path_factory) -> gate.Snapshot:
    tree = tmp_path_factory.mktemp("head")
    extract("HEAD", tree, gate.RENDER_TREES, repo=REPO)
    return gate.snapshot(tree, ROLES)


def test_a_shortened_deferred_file_keeps_the_kustomization(tmp_path, head_snapshot):
    extract("HEAD", tmp_path, gate.RENDER_TREES, repo=REPO)
    _rewrite_deferred_file(tmp_path, f"files[{FILE!r}] = files[{FILE!r}][:1]")
    head = gate.snapshot(tmp_path, ROLES)
    assert DEFERRED in head.deferred
    lost = set(head_snapshot.objects["headlamp"]) - set(head.objects["headlamp"])
    assert {(i.split("/")[0], i.split("/")[-1]) for i in lost} == {
        ("RoleBinding", "headlamp-prometheus-proxy"),
    }
    problems = gate.removal_problems(head_snapshot, head, set())
    assert len(problems) == len(lost) and all(p.startswith("arm 3:") for p in problems)


def test_a_dropped_deferred_file_removes_the_kustomization(
    tmp_path: Path, head_snapshot
):
    extract("HEAD", tmp_path, gate.RENDER_TREES, repo=REPO)
    _rewrite_deferred_file(tmp_path, f"del files[{FILE!r}]")
    defaults = tmp_path / ROLE / "defaults/main.yml"
    defaults.write_text(defaults.read_text() + "manifests_deferred_files: []\n")
    assert DEFERRED in head_snapshot.deferred
    assert DEFERRED not in gate.snapshot(tmp_path, ROLES).deferred
