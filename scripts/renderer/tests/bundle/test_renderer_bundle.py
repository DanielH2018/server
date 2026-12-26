"""The bundle writer: `flux/<tag>.yaml`, the root's list and `digests.json`.

Most fixtures are file maps handed to `bundle_files` and `digests`, so no role renders. The
determinism pair runs the real CLI on littlelink. `dependsOn` and the reserved names are in
`test_renderer_bundle_ordering.py`.

Run: uv run pytest scripts/renderer/tests/bundle/test_renderer_bundle.py
"""

import json
import pytest

from deploy_tools.changed_set import changed_set
from lib import yaml_fast
from lib.exit_codes import RENDER_BAD_ARGS, RENDER_OK
from lib.json_types import as_object, as_object_list
from lib.tag_kinds import DEFERRED
from renderer import homelab_render
from renderer.renderer_lib.bundle import (
    DIGESTS,
    FLUX_INDEX,
    SHARED_KINDS,
    CONTENT_DIGEST,
    UNCLASSIFIED,
    bundle_files,
    rules_missing,
)
from renderer.renderer_lib.cluster import KUSTOMIZATION, RenderedTag, kustomization_text
from renderer.renderer_lib.placeholders import apply_placeholders, sentinel

TIMEOUT = "600s"
DEPLOYMENT = "kind: Deployment\nmetadata:\n  name: {name}\nspec:\n  value: {value}\n"
EMAIL = "email=ENC[AES256_GCM,data:eA==,iv:aQ==,tag:dA==,type:str]\n"
CLUSTER_VARS_DIR = "cluster/cluster-vars"


def _tag(name: str, value: str = "plain") -> RenderedTag:
    files = {"deployment.yaml": DEPLOYMENT.format(name=name, value=value)}
    return RenderedTag(name, {**files, KUSTOMIZATION: kustomization_text(files)})


def _bundle(*tags: RenderedTag, keys=("email",), email=EMAIL) -> dict[str, str]:
    """The bundle files for `tags`, through the placeholder passes.

    `email` is the text of that secret's file. No tag names the secret `unread`.
    """
    result = apply_placeholders(list(tags), keys)
    directories = {n: f for t in result.tags for n, f in t.directories().items()}
    return bundle_files(
        directories,
        result.key_sets,
        [t.tag for t in result.tags],
        TIMEOUT,
        {"email": email, "unread": "unread=ENC[x]\n"},
    )


def _expected(name: str) -> dict:
    """The per-tag Kustomization, without `postBuild`."""
    return {
        "apiVersion": "kustomize.toolkit.fluxcd.io/v1",
        "kind": "Kustomization",
        "metadata": {"name": name, "namespace": "flux-system"},
        "spec": {
            "sourceRef": {"kind": "OCIRepository", "name": "homelab"},
            "path": f"./cluster/{name}",
            "interval": "10m",
            "retryInterval": "2m",
            "timeout": TIMEOUT,
            "prune": True,
            "wait": True,
        },
    }


def _with_content(expected: dict, files: dict[str, str]) -> dict:
    """`expected` carrying the tag's `own` digest from the bundle's `digests.json`."""
    own = json.loads(files[DIGESTS])[expected["metadata"]["name"]]["own"]
    expected["metadata"]["annotations"] = {CONTENT_DIGEST: own}
    return expected


def test_a_tag_holding_a_placeholder_gets_substitute_from_and_the_cluster_vars_edge():
    files = _bundle(_tag("bento-pdf", sentinel("email")))
    expected = _with_content(_expected("bento-pdf"), files)
    expected["spec"]["postBuild"] = {
        "substituteFrom": [{"kind": "Secret", "name": "homelab-cluster-vars"}]
    }
    expected["spec"]["dependsOn"] = [{"name": "cluster-vars"}]
    assert yaml_fast.safe_load(files["flux/bento-pdf.yaml"]) == expected


def _pihole(main: str, deferred: str) -> RenderedTag:
    return RenderedTag(
        "pihole",
        _tag("pihole", main).files,
        {DEFERRED: _tag("pihole-deferred", deferred).files},
    )


def _specs(tag: RenderedTag) -> list[dict]:
    """The specs of `flux/pihole.yaml`'s two documents, `pihole` then `pihole-deferred`."""
    docs: list[dict] = as_object_list(
        list(yaml_fast.safe_load_all(_bundle(tag)["flux/pihole.yaml"])), "pihole.yaml"
    )
    assert [d["metadata"]["name"] for d in docs] == ["pihole", "pihole-deferred"]
    return [d["spec"] for d in docs]


def test_only_a_tags_own_directory_with_a_placeholder_substitutes():
    """`<tag>` holds a placeholder and `<tag>-deferred` none, as the fixture asks.

    It goes red on a writer that gives `<tag>-deferred` `postBuild` because its tag
    substitutes.
    """
    main, deferred = _specs(_pihole(sentinel("email"), "plain"))
    assert main["dependsOn"] == [{"name": "cluster-vars"}]
    assert "postBuild" in main
    assert deferred["dependsOn"] == [{"name": "pihole"}]
    assert "postBuild" not in deferred


def test_a_placeholder_only_in_deferred_substitutes_there_and_counts_for_the_tag():
    """The reverse split: no edge on `<tag>`, while the footprint rule still counts it."""
    tag = _pihole("plain", sentinel("email"))
    main, deferred = _specs(tag)
    assert "dependsOn" not in main and "postBuild" not in main
    assert deferred["dependsOn"] == [{"name": "cluster-vars"}, {"name": "pihole"}]
    assert "postBuild" in deferred
    old = json.loads(_bundle(tag)[DIGESTS])
    new = json.loads(_bundle(tag, email="email=ENC[y]\n")[DIGESTS])
    assert old["pihole"]["footprint"] != new["pihole"]["footprint"]


def test_two_renders_of_one_tree_write_identical_bundles(tmp_path):
    texts = []
    for name in ("first", "second"):
        out = tmp_path / name
        assert homelab_render.cluster(out, ["littlelink"], None) == RENDER_OK
        texts.append(
            {
                p.relative_to(out).as_posix(): p.read_bytes()
                for p in sorted(out.rglob("*"))
                if p.is_file() and not p.is_relative_to(out / "cluster" / "littlelink")
            }
        )
    # The image contexts are compared too, and are no bundle file (D5.4a1).
    assert texts[0] == texts[1]
    assert sorted(p for p in texts[0] if not p.startswith(("images/", "README"))) == [
        f"{CLUSTER_VARS_DIR}/kustomization.yaml",
        "cluster/homelab-namespace/kustomization.yaml",
        "cluster/homelab-namespace/limitrange.yaml",
        "cluster/homelab-namespace/namespace.yaml",
        "cluster/soak/configmap.yaml",
        "cluster/soak/job.yaml",
        "cluster/soak/kustomization.yaml",
        "cluster/soak/rbac.yaml",
        DIGESTS,
        "flux/cluster-vars.yaml",
        "flux/homelab-namespace.yaml",
        "flux/kustomization.yaml",
        "flux/littlelink.yaml",
        "flux/soak.yaml",
    ]
    assert set(json.loads(texts[0][DIGESTS])) == {
        "cluster-vars",
        "homelab-namespace",
        "littlelink",
        "soak",
        UNCLASSIFIED,
    }


def test_every_shared_kind_has_a_footprint_rule():
    assert rules_missing(SHARED_KINDS) == []
    assert rules_missing({"cluster-vars"}, {"cluster-vars": lambda f: f.tags}) == []


def test_a_shared_kind_without_a_footprint_rule_is_flagged():
    assert rules_missing({"cluster-vars"}, {}) == ["cluster-vars"]


def test_the_written_digests_json_is_the_shape_land_wait_reads():
    """D2.3's `changed_set` reads the file the renderer writes, without widening."""
    old = json.loads(_bundle(_tag("bento-pdf"), _tag("sonarr"))[DIGESTS])
    new = json.loads(_bundle(_tag("bento-pdf", "edited"), _tag("sonarr"))[DIGESTS])
    graph = {"bento-pdf": [], "sonarr": []}
    assert changed_set(old, old, graph).names == frozenset()
    assert changed_set(old, old, graph).widened == ""
    moved = changed_set(new, old, graph)
    # `soak` joins by C2's rule, because the set holds a tag.
    assert moved.names == {"bento-pdf", "soak"} and moved.widened == ""


def test_the_cluster_vars_kustomization_decrypts_with_the_cluster_key():
    """With a substituting tag beside it, `cluster-vars` still gets no `postBuild` or edge."""
    files = _bundle(_tag("bento-pdf", sentinel("email")))
    expected = _expected("cluster-vars")
    expected["spec"]["deletionPolicy"] = "Orphan"
    expected["spec"]["decryption"] = {
        "provider": "sops",
        "secretRef": {"name": "sops-age"},
    }
    assert yaml_fast.safe_load(files["flux/cluster-vars.yaml"]) == expected


def test_the_cluster_vars_directory_generates_the_secret_from_the_files_tags_name():
    files = _bundle(_tag("bento-pdf", sentinel("email")))
    assert files[f"{CLUSTER_VARS_DIR}/email.sops.env"] == EMAIL
    assert f"{CLUSTER_VARS_DIR}/unread.sops.env" not in files
    assert yaml_fast.safe_load(files[f"{CLUSTER_VARS_DIR}/kustomization.yaml"]) == {
        "apiVersion": "kustomize.config.k8s.io/v1beta1",
        "kind": "Kustomization",
        "namespace": "flux-system",
        "generatorOptions": {"disableNameSuffixHash": True},
        "secretGenerator": [
            {"name": "homelab-cluster-vars", "envs": ["email.sops.env"]}
        ],
    }


def test_a_shared_only_render_holds_the_root_and_cluster_vars_and_no_tag(tmp_path):
    out = tmp_path / "out"
    assert homelab_render.cluster(out, None, None, shared_only=True) == RENDER_OK
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*.*")) == [
        "README.md",
        f"{CLUSTER_VARS_DIR}/kustomization.yaml",
        "cluster/homelab-namespace/kustomization.yaml",
        "cluster/homelab-namespace/limitrange.yaml",
        "cluster/homelab-namespace/namespace.yaml",
        "cluster/soak/configmap.yaml",
        "cluster/soak/job.yaml",
        "cluster/soak/kustomization.yaml",
        "cluster/soak/rbac.yaml",
        DIGESTS,
        "flux/cluster-vars.yaml",
        "flux/homelab-namespace.yaml",
        "flux/kustomization.yaml",
        "flux/soak.yaml",
    ]
    assert as_object(
        yaml_fast.safe_load((out / FLUX_INDEX).read_text()), "kustomization.yaml"
    )["resources"] == [
        "cluster-vars.yaml",
        "homelab-namespace.yaml",
        "soak.yaml",
    ]
    assert set(json.loads((out / DIGESTS).read_text())) == {
        "cluster-vars",
        "homelab-namespace",
        "soak",
        UNCLASSIFIED,
    }


def test_shared_only_beside_role_is_a_usage_error(tmp_path):
    argv = ["cluster", "--out", str(tmp_path), "--shared-only", "--role", "littlelink"]
    with pytest.raises(SystemExit) as exc:
        homelab_render.main(argv)
    assert exc.value.code == RENDER_BAD_ARGS
