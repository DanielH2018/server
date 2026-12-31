"""The first PR of *Retiring a flux-owned service* in docs/deploy/flux-deploy-plane.md, rendered.

netpol-baseline stands in for a retiring service with a deferred file. `<tag>-deferred` keeps
`deletionPolicy: Orphan`, so only its inventory prune deletes its objects, and that needs the
Kustomization to outlive them.

Run: uv run pytest scripts/validate/tests/renders/test_validate_cross_plane_retirement.py
"""

from pathlib import Path

import pytest

from lib.git import extract
from lib.repo_paths import REPO
from validate import render_diff_gates as gate

ROLES = ("netpol-baseline",)
ROLE = "k8s/roles/netpol-baseline"


def _rewrite_deferred_files(tree: Path, statement: str) -> None:
    """Make `deferred` of the builder in `tree` run `statement` on `files`, what it returns."""
    builder = tree / ROLE / "builder.py"
    renamed = builder.read_text().replace("def deferred(", "def _built(", 1)
    builder.write_text(
        renamed
        + "\n\ndef deferred(ctx):\n"
        + f"    files = _built(ctx)\n    {statement}\n    return files\n"
    )


@pytest.fixture(scope="module")
def head_snapshot(tmp_path_factory) -> gate.Snapshot:
    tree = tmp_path_factory.mktemp("head")
    extract("HEAD", tree, gate.RENDER_TREES, repo=REPO)
    return gate.snapshot(tree, tree / "out", ROLES)


def test_an_emptied_deferred_file_keeps_the_kustomization_and_drops_every_object(
    tmp_path, head_snapshot
):
    extract("HEAD", tmp_path, gate.RENDER_TREES, repo=REPO)
    _rewrite_deferred_files(tmp_path, "files = {name: [] for name in files}")
    head = gate.snapshot(tmp_path, tmp_path / "out", ROLES)
    # `<tag>-deferred` depends on `<tag>`, so the edge is there while its Kustomization is.
    assert ROLES[0] in head.deps[ROLES[0]]
    before, after = head_snapshot.objects[ROLES[0]], head.objects[ROLES[0]]
    # The verify Job is renamed with the policies it digests, which the gate does not count.
    lost = {i for i in set(before) - set(after) if not i.startswith("Job/")}
    assert {(i.split("/")[0], i.split("/")[-1]) for i in lost} == {
        ("NetworkPolicy", "alertmanager-callers"),
        ("NetworkPolicy", "loki-callers"),
        ("NetworkPolicy", "netpol-baseline-observability"),
        ("NetworkPolicy", "prometheus-callers"),
    }
    problems = gate.removal_problems(head_snapshot, head, set())
    assert len(problems) == len(lost) and all(p.startswith("arm 3:") for p in problems)
