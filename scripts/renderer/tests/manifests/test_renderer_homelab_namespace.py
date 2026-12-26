"""The shared kind `homelab-namespace` and the edge every `homelab` tag takes to it (D5 step 30).

The kind renders the `homelab` Namespace with the prune exemption `prune_label.py` stamps on a
flux-owned tag's Namespace, and the LimitRange from `k8s_default_limitrange`. A tag with a
document in `k8s_namespace`, in any of its directories, depends on the kind, and the tag's
pre-apply kinds copy the edge.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_homelab_namespace.py
"""

from _fixture_bundle import TIMEOUT, bundle, configmap, depends, kustomizations

from renderer.renderer_lib import cluster as cluster_mod
from renderer.renderer_lib.bundle import homelab_namespace_files
from renderer.renderer_lib.namespace import HOMELAB_NAMESPACE
from renderer.renderer_lib.ordering import Ordering
from renderer.renderer_lib.prune_label import label

HOMELAB = Ordering(workload_namespace="homelab")


DIRECTORIES = {
    "sonarr": configmap("homelab"),
    "deferred-only": configmap("observability"),
    "deferred-only-deferred": configmap("homelab"),
    "pihole": configmap("homelab"),
    "pihole-precheck": configmap("homelab"),
    "elsewhere": configmap("kube-system"),
}
TAGS = ["deferred-only", "elsewhere", "pihole", "sonarr"]


def test_a_tag_rendering_into_homelab_depends_on_the_kind():
    docs = kustomizations(bundle(DIRECTORIES, TAGS, HOMELAB))
    assert HOMELAB_NAMESPACE in depends(docs["sonarr"])
    # Its only `homelab` document is deferred, and `<tag>` still takes the edge.
    assert HOMELAB_NAMESPACE in depends(docs["deferred-only"])
    # A pre-apply kind runs before `<tag>`, so it copies the edge.
    assert HOMELAB_NAMESPACE in depends(docs["pihole-precheck"])
    assert HOMELAB_NAMESPACE not in depends(docs["elsewhere"])


def test_the_bundle_ordering_names_k8s_namespace():
    assert cluster_mod.bundle_ordering().workload_namespace == "homelab"


def test_the_namespace_carries_the_prune_exemption_prune_label_stamps():
    text = homelab_namespace_files(TIMEOUT)[
        f"cluster/{HOMELAB_NAMESPACE}/namespace.yaml"
    ]
    assert "kustomize.toolkit.fluxcd.io/prune: disabled" in text
    assert label(text, "homelab-namespace/namespace.yaml") == text


def test_the_kustomization_orphans_its_objects_and_waits_on_nothing():
    files = homelab_namespace_files(TIMEOUT)
    doc = kustomizations(files)[HOMELAB_NAMESPACE]
    assert doc["spec"]["deletionPolicy"] == "Orphan"
    assert doc["spec"]["path"] == f"./cluster/{HOMELAB_NAMESPACE}"
    assert "dependsOn" not in doc["spec"]
