"""The generated `dependsOn`, the per-tag kinds and the reserved tag names (D4.2, D5.1a1).

Most fixtures hand `bundle_files` a fixture `Ordering`, so no role renders. The reserved-name
refusal and the cycle refusal run the real CLI on littlelink and bento-pdf.

Run: uv run pytest scripts/renderer/tests/bundle/test_renderer_bundle_ordering.py
"""

import pytest
import yaml

from lib import yaml_fast
from lib.exit_codes import RENDER_REFUSED
from lib.json_types import as_object, as_object_list
from lib.k8s_roles import role_defaults
from renderer import homelab_render
from renderer.renderer_lib import cluster as cluster_mod
from renderer.renderer_lib.bundle import (
    SHARED_KINDS,
    bundle_files,
)
from lib.tag_kinds import TAG_KINDS
from renderer.renderer_lib.ordering import (
    Ordering,
)

TIMEOUT = "600s"
CONFIGMAP = "kind: ConfigMap\nmetadata:\n  name: x\n  namespace: {namespace}\n"


def _docs(ordering: Ordering, tags, directories=None) -> dict[str, dict]:
    """Every tag Kustomization `bundle_files` writes for `tags`, by name."""
    files = bundle_files(directories or {}, {}, tags, TIMEOUT, {}, (), ordering)
    docs: list[dict] = [
        as_object(doc, f"{tag}.yaml")
        for tag in tags
        for doc in yaml_fast.safe_load_all(files[f"flux/{tag}.yaml"])
    ]
    return {doc["metadata"]["name"]: doc for doc in docs}


def _depends(doc: dict) -> list[str]:
    return [edge["name"] for edge in doc["spec"].get("dependsOn", [])]


def _deferring(*tags: str, namespace: str = "homelab") -> dict:
    """A `<tag>` and a `<tag>-deferred` directory for each of `tags`."""
    files = {"x.yaml": CONFIGMAP.format(namespace=namespace)}
    return {name: files for tag in tags for name in (tag, f"{tag}-deferred")}


def test_an_edge_to_a_name_that_is_no_k8s_tag_fails_the_bundle():
    ordering = Ordering(deps={"texbrain": ["authelia", "gone"], "authelia": []})
    with pytest.raises(ValueError, match=r"names no k8s tag.*texbrain -> gone$"):
        _docs(ordering, ["texbrain"])


def test_a_deferred_document_in_a_role_created_namespace_waits_on_that_role():
    """The namespace's role is an edge, and a role that is no k8s tag fails the bundle."""
    directories = _deferring("headlamp", namespace="observability")
    roles = {"observability": "observability"}
    ordering = Ordering(deps={"observability": []}, namespace_roles=roles)
    doc = _docs(ordering, ["headlamp"], directories)["headlamp-deferred"]
    assert _depends(doc) == ["headlamp", "observability"]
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
    files = {"x.yaml": CONFIGMAP.format(namespace="homelab")}
    names = [
        "pihole",
        "pihole-deferred",
        "pihole-snapshot",
        "pihole-verify",
        "bento-pdf",
    ]
    return {name: files for name in names}


def test_a_tags_kinds_follow_it_in_its_file_in_suffix_order():
    docs = _docs(Ordering(), ["bento-pdf", "pihole"], _every_kind())
    files = bundle_files(_every_kind(), {}, ["bento-pdf", "pihole"], TIMEOUT, {})
    pihole: list[dict] = as_object_list(
        list(yaml_fast.safe_load_all(files["flux/pihole.yaml"])), "pihole.yaml"
    )
    assert [d["metadata"]["name"] for d in pihole] == [
        "pihole",
        "pihole-deferred",
        "pihole-snapshot",
        "pihole-verify",
    ]
    assert docs["pihole-snapshot"]["spec"]["path"] == "./cluster/pihole-snapshot"


POLICY_TAGS = ["bento-pdf", "flux", "pihole"]
PIHOLE_KINDS = [kind.name("pihole") for kind in TAG_KINDS]
# The Kustomizations of `_policy_bundle` that take the default deletion policy.
SWITCHED = ["bento-pdf", "pihole", "pihole-snapshot", "pihole-prepull"]


def _policy_bundle() -> dict[str, str]:
    """A bundle holding `flux`, `flux-deferred` and every per-tag kind beside the shared kinds."""
    directories = _every_kind() | {
        name: {"x.yaml": CONFIGMAP.format(namespace="homelab")}
        for name in (
            "flux",
            "flux-deferred",
            *PIHOLE_KINDS,
        )
    }
    return bundle_files(directories, {}, POLICY_TAGS, TIMEOUT, {})


def _policies(files: dict[str, str]) -> dict[str, str | None]:
    """Each Kustomization in the `flux/` files mapped to its `deletionPolicy`."""
    docs: list[dict] = [
        as_object(doc, path)
        for path, text in files.items()
        if path.startswith("flux/") and not path.endswith("kustomization.yaml")
        for doc in yaml_fast.safe_load_all(text)
    ]
    return {doc["metadata"]["name"]: doc["spec"].get("deletionPolicy") for doc in docs}


def _orphan_missing(files: dict[str, str]) -> list[str]:
    """Each Kustomization of the kept set that lacks `deletionPolicy: Orphan`."""
    return [
        name
        for name, policy in _policies(files).items()
        if name not in SWITCHED and policy != "Orphan"
    ]


def _switched_with_a_policy(files: dict[str, str]) -> list[str]:
    """Each switched Kustomization that does not take the default deletion policy."""
    policies = _policies(files)
    return [name for name in SWITCHED if policies[name] is not None]


def test_the_kept_set_is_clean_and_covers_every_shared_kind():
    files = _policy_bundle()
    assert {
        "flux",
        "flux-deferred",
        "cluster-vars",
        *SHARED_KINDS,
        *PIHOLE_KINDS,
    } <= set(_policies(files))
    assert _orphan_missing(files) == []


def test_every_switched_kustomization_taking_the_default_policy_is_clean():
    assert _switched_with_a_policy(_policy_bundle()) == []


def test_a_verify_kind_depends_on_its_tags_deferred_kustomization():
    docs = _docs(Ordering(), ["pihole"], _every_kind())
    assert _depends(docs["pihole-verify"]) == ["pihole-deferred"]


def test_a_verify_kind_waits_on_the_last_kustomization_of_each_tag_it_names():
    """A named tag's `-deferred` stands in for it, and a name that is no k8s tag fails."""
    directories = _every_kind() | {"bento-pdf-verify": {}}
    ordering = Ordering(verify_after={"bento-pdf": ["pihole"]})
    doc = _docs(ordering, ["bento-pdf", "pihole"], directories)["bento-pdf-verify"]
    assert _depends(doc) == ["bento-pdf", "pihole-deferred"]
    ordering = Ordering(verify_after={"bento-pdf": ["pihole", "gone"]})
    with pytest.raises(ValueError, match=r"bento-pdf-verify -> gone$"):
        _docs(ordering, ["bento-pdf", "pihole"], directories)


def test_crowdsec_verify_waits_on_the_rolled_traefik():
    """The ban proof reads the edge, so it must probe the Traefik pod a roll brought."""
    ordering = cluster_mod.bundle_ordering()
    assert ordering.verify_after["crowdsec"] == ["traefik"]
    directories = {name: {} for name in ("crowdsec", "crowdsec-verify", "traefik")}
    docs = _docs(ordering, ["crowdsec", "traefik"], directories)
    assert "traefik" in _depends(docs["crowdsec-verify"])


@pytest.mark.parametrize("value", [[], ["crowdsec"], "{{ edges }}"])
def test_a_verify_after_that_is_not_a_list_of_other_tags_is_a_problem(tmp_path, value):
    defaults = tmp_path / "crowdsec" / "defaults"
    defaults.mkdir(parents=True)
    (defaults / "main.yml").write_text(yaml.safe_dump({"flux_verify_after": value}))
    found, problems = role_defaults(["crowdsec"], tmp_path)
    assert found == {}
    assert problems and "flux_verify_after" in problems[0]


def test_a_snapshot_kind_inherits_its_tags_edges_and_the_tag_waits_on_it():
    # fact: k8s/roles/volume-snapshot/CLAUDE.md#What fails the Job
    ordering = Ordering(deps={"pihole": ["bento-pdf", "traefik"], "traefik": []})
    docs = _docs(ordering, ["bento-pdf", "pihole"], _every_kind())
    assert _depends(docs["pihole-snapshot"]) == ["bento-pdf", "traefik"]
    assert _depends(docs["pihole"]) == ["bento-pdf", "pihole-snapshot", "traefik"]


def test_a_prepull_kind_inherits_its_tags_edges_beside_the_snapshot():
    ordering = Ordering(deps={"pihole": ["bento-pdf", "traefik"], "traefik": []})
    directories = _every_kind() | {"pihole-prepull": {}}
    docs = _docs(ordering, ["bento-pdf", "pihole"], directories)
    assert _depends(docs["pihole-prepull"]) == ["bento-pdf", "traefik"]
    assert _depends(docs["pihole-snapshot"]) == ["bento-pdf", "traefik"]
    assert _depends(docs["pihole"]) == [
        "bento-pdf",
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
    assert _depends(docs["last"]) == ["pihole-deferred"]
