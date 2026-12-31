"""The role-owned kind that applies before `<tag>`: a builder's `precheck` into `<tag>-precheck`.

A role ships a pre-apply check, such as pihole's sibling guard, as its builder's `precheck`
function. The renderer writes it to `cluster/<tag>-precheck/` and its own Kustomization, which
`<tag>` depends on, so a failing check holds the tag. `check-bundle` allows the Kustomization
only for a role whose builder defines one. test_renderer_bundle_ordering.py holds the edges
every pre-apply kind takes, and test_renderer_job_census.py the rows a `precheck` Job meets.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_precheck.py
"""

import shutil

import pytest
from _fixture_bundle import bundle, configmap, depends, kustomizations

from deploy_tools import bundle_census
from lib.exit_codes import FAILED, OK, RENDER_OK
from lib.repo_paths import K8S_ROLES
from renderer import homelab_render
from renderer.renderer_lib.ordering import Ordering, kustomization_edges
from renderer.renderer_lib.placeholders import render_placeholders

TAG = "littlelink"
PRECHECK = f"{TAG}-precheck"
CHECK_BUILDER = """

def precheck(ctx):
    name = f"{ctx['manifests_service']}-precheck"
    return {
        "precheck-check.yaml": [
            {"kind": "ConfigMap", "metadata": {"name": name, "namespace": "default"}}
        ]
    }
"""


def test_a_rendered_precheck_directory_applies_before_its_tag_and_passes_check_bundle(
    tmp_path, capsys
):
    """The renderer writes `<tag>-precheck` from the role's input, and `<tag>` waits on it.

    The same bundle checked against the tree's littlelink, which ships no precheck manifest,
    fails, so the census allows the kind only for the role whose input calls for it.
    """
    roles = tmp_path / "roles"
    shutil.copytree(K8S_ROLES / TAG, roles / TAG)
    with (roles / TAG / "builder.py").open("a") as builder:
        builder.write(CHECK_BUILDER)
    out = tmp_path / "out"
    code = homelab_render.cluster(
        out,
        [TAG],
        None,
        render=lambda tags, keys: render_placeholders(tags, keys, roles=roles),
        vendored=roles,
    )
    assert code == RENDER_OK
    rendered = out / "cluster" / PRECHECK
    assert rendered.is_dir(), f"no cluster/{PRECHECK}/ was rendered"
    assert sorted(p.name for p in rendered.iterdir()) == [
        "kustomization.yaml",
        "precheck-check.yaml",
    ]
    assert f"name: {PRECHECK}" in (rendered / "precheck-check.yaml").read_text()
    path = f"flux/{TAG}.yaml"
    docs = kustomizations({path: (out / path).read_text()})
    assert set(docs) == {TAG, PRECHECK}
    assert PRECHECK in depends(docs[TAG])
    assert TAG not in depends(docs[PRECHECK])

    assert bundle_census.report(out, [TAG], roles) == OK
    capsys.readouterr()
    assert bundle_census.report(out, [TAG]) == FAILED


def _prechecking(namespace: str = "homelab") -> dict:
    """Directories for `bento-pdf`, and for `pihole` with a precheck in `namespace`."""
    return {
        "bento-pdf": configmap(),
        "pihole": configmap(),
        "pihole-precheck": configmap(namespace),
    }


def test_a_precheck_document_in_a_role_created_namespace_waits_on_that_role():
    """The kind applies before `<tag>`, so its namespace must come from somewhere else."""
    directories = _prechecking(namespace="observability")
    roles = {"observability": "observability"}
    ordering = Ordering(deps={"observability": []}, namespace_roles=roles)
    edges = kustomization_edges(["pihole"], directories, ordering)
    assert "observability" in edges["pihole-precheck"].kept
    with pytest.raises(ValueError, match=r"pihole-precheck -> observability$"):
        kustomization_edges(["pihole"], directories, Ordering(namespace_roles=roles))


def test_a_precheck_in_a_namespace_its_own_tag_creates_fails_the_render():
    """The namespace would not exist before the precheck applies, so the edge is kept and cycles."""
    ordering = Ordering(namespace_roles={"homelab": "pihole"})
    with pytest.raises(ValueError, match="pihole-precheck -> pihole"):
        bundle(_prechecking(), ["bento-pdf", "pihole"], ordering)
