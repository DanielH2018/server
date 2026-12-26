"""The generated `dependsOn`, the per-tag kinds and the reserved tag names (D4.2, D5.1a1).

Most fixtures hand `_fixture_bundle.bundle` a fixture `Ordering`, so no role renders. The reserved-name
refusal and the cycle refusal run the real CLI on littlelink and bento-pdf.

Run: uv run pytest scripts/renderer/tests/bundle/test_renderer_bundle_ordering.py
"""

import pytest
from _fixture_bundle import bundle, configmap, depends, kustomizations

from lib.exit_codes import RENDER_REFUSED
from renderer import homelab_render
from renderer.renderer_lib import cluster as cluster_mod
from renderer.renderer_lib.bundle import SHARED_KINDS
from lib.tag_kinds import TAG_KINDS
from renderer.renderer_lib.ordering import Ordering


def _docs(ordering: Ordering, tags, directories=None) -> dict[str, dict]:
    return kustomizations(bundle(directories or {}, tags, ordering))


def test_an_edge_to_a_name_that_is_no_k8s_tag_fails_the_bundle():
    ordering = Ordering(deps={"texbrain": ["authelia", "gone"], "authelia": []})
    with pytest.raises(ValueError, match=r"names no k8s tag.*texbrain -> gone$"):
        _docs(ordering, ["texbrain"])


def test_a_deferred_document_in_a_role_created_namespace_waits_on_that_role():
    """The namespace's role is an edge, and a role that is no k8s tag fails the bundle."""
    files = configmap("observability")
    directories = {"headlamp": files, "headlamp-deferred": files}
    roles = {"observability": "observability"}
    ordering = Ordering(deps={"observability": []}, namespace_roles=roles)
    doc = _docs(ordering, ["headlamp"], directories)["headlamp-deferred"]
    assert depends(doc) == ["headlamp", "observability"]
    with pytest.raises(ValueError, match=r"headlamp-deferred -> observability$"):
        _docs(Ordering(namespace_roles=roles), ["headlamp"], directories)


def test_the_render_refuses_a_cycle_and_writes_nothing(tmp_path, capsys):
    out = tmp_path / "out"
    tags = ["bento-pdf", "littlelink"]
    code = homelab_render.cluster(
        out,
        tags,
        None,
        ordering=lambda: Ordering(
            deps={"bento-pdf": ["littlelink"], "littlelink": ["bento-pdf"]}
        ),
    )
    assert code == RENDER_REFUSED
    assert "cycle, bento-pdf -> littlelink -> bento-pdf" in capsys.readouterr().err
    assert not out.exists() or list(out.iterdir()) == []


def test_the_live_ordering_reads_the_dep_map_and_its_rules():
    """bento-pdf is routed behind Authelia, so the dependency map gives it both edges."""
    ordering = cluster_mod.bundle_ordering()
    assert {"authelia", "traefik"} <= set(ordering.deps["bento-pdf"])
    assert "netpol-baseline" in ordering.applies_last
    assert ordering.namespace_roles == {"observability": "observability"}


@pytest.mark.parametrize(
    "tag, kinds",
    [
        ("homelab", SHARED_KINDS),
        ("littlelink", frozenset({"littlelink"})),
        ("fixture-deferred", SHARED_KINDS),
        ("soak", SHARED_KINDS),
    ],
)
def test_the_render_refuses_a_reserved_tag_and_writes_nothing(
    tmp_path, capsys, tag, kinds
):
    out = tmp_path / "out"
    out.mkdir()
    assert homelab_render.cluster(out, [tag], None, kinds=kinds) == RENDER_REFUSED
    assert (
        "a name ending in -deferred, -snapshot, -prepull, -precheck or -verify"
        in capsys.readouterr().err
    )
    assert list(out.iterdir()) == []


def _every_kind() -> dict:
    """Directories for `pihole` with every per-tag kind, and a plain `bento-pdf`."""
    names = ["pihole", *(kind.name("pihole") for kind in TAG_KINDS), "bento-pdf"]
    return {name: configmap() for name in names}


def test_a_tags_kinds_follow_it_in_its_file_in_suffix_order():
    files = bundle(_every_kind(), ["bento-pdf", "pihole"])
    docs = kustomizations({"flux/pihole.yaml": files["flux/pihole.yaml"]})
    assert list(docs) == [
        "pihole",
        "pihole-deferred",
        "pihole-snapshot",
        "pihole-prepull",
        "pihole-precheck",
        "pihole-verify",
    ]
    assert docs["pihole-snapshot"]["spec"]["path"] == "./cluster/pihole-snapshot"


def test_each_kustomization_orphans_its_objects_or_goes_with_its_role():
    directories = _every_kind() | {"flux": configmap(), "flux-deferred": configmap()}
    docs = _docs(Ordering(), ["bento-pdf", "flux", "pihole"], directories)
    assert {n: doc["spec"].get("deletionPolicy") for n, doc in docs.items()} == {
        "bento-pdf": None,
        "pihole": None,
        "pihole-snapshot": None,
        "pihole-prepull": None,
        "pihole-deferred": "Orphan",
        "pihole-precheck": "Orphan",
        "pihole-verify": "Orphan",
        "flux": "Orphan",
        "flux-deferred": "Orphan",
        "cluster-vars": "Orphan",
        "homelab-namespace": "Orphan",
        "soak": "Orphan",
    }


def test_a_verify_kind_depends_on_its_tags_deferred_kustomization():
    docs = _docs(Ordering(), ["pihole"], _every_kind())
    assert depends(docs["pihole-verify"]) == ["pihole-deferred"]


def test_a_verify_kind_waits_on_the_last_kustomization_of_each_tag_it_names():
    """A named tag's `-deferred` stands in for it, and a name that is no k8s tag fails."""
    directories = _every_kind() | {"bento-pdf-verify": {}}
    ordering = Ordering(verify_after={"bento-pdf": ["pihole"]})
    doc = _docs(ordering, ["bento-pdf", "pihole"], directories)["bento-pdf-verify"]
    assert depends(doc) == ["bento-pdf", "pihole-deferred"]
    ordering = Ordering(verify_after={"bento-pdf": ["pihole", "gone"]})
    with pytest.raises(ValueError, match=r"bento-pdf-verify -> gone$"):
        _docs(ordering, ["bento-pdf", "pihole"], directories)


def test_crowdsec_verify_waits_on_the_rolled_traefik():
    """The ban proof reads the edge, so it must probe the Traefik pod a roll brought."""
    ordering = cluster_mod.bundle_ordering()
    assert ordering.verify_after["crowdsec"] == ["traefik"]
    directories = {name: {} for name in ("crowdsec", "crowdsec-verify", "traefik")}
    docs = _docs(ordering, ["crowdsec", "traefik"], directories)
    assert "traefik" in depends(docs["crowdsec-verify"])


def test_a_snapshot_kind_inherits_its_tags_edges_and_the_tag_waits_on_it():
    # fact: k8s/roles/volume-snapshot/CLAUDE.md#What fails the Job
    ordering = Ordering(deps={"pihole": ["bento-pdf", "traefik"], "traefik": []})
    docs = _docs(ordering, ["bento-pdf", "pihole"], _every_kind())
    for kind in ("snapshot", "prepull", "precheck"):
        assert depends(docs[f"pihole-{kind}"]) == ["bento-pdf", "traefik"], kind
    assert depends(docs["pihole"]) == [
        "bento-pdf",
        "pihole-precheck",
        "pihole-prepull",
        "pihole-snapshot",
        "traefik",
    ]


def test_an_applies_last_tag_waits_on_no_other_tags_snapshot_or_verify():
    """A guard of the `# DECIDED:` choice in ordering.py, not of a change this step made.

    It fails only on a change that adds such an edge on purpose.
    """
    ordering = Ordering(deps={"last": []}, applies_last=frozenset({"last"}))
    docs = _docs(ordering, ["last", "pihole"], _every_kind() | {"last": {}})
    assert depends(docs["last"]) == ["pihole-deferred"]
