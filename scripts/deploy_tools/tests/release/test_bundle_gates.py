"""`promote.py check-bundle`'s source and host gates, each a clean and flagged pair.

Every fixture bundle publishes headlamp with a copy of its rendered routes
(`_bundle_fixtures.py`), against a fixture inventory and a fixture `secrets/` directory whose
files are empty, because the gates read the names only.

Run: uv run pytest scripts/deploy_tools/tests/release/test_bundle_gates.py
"""

from collections.abc import Mapping
from collections.abc import Set as AbstractSet

import pytest
from _bundle_fixtures import bundle, route

from deploy_tools import bundle_gates
from lib import secret_store
from lib.estate import Inventory
from renderer.renderer_lib.bundle import write_bundle

DOMAIN = "example.test"
CONFIGMAP = "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: x\n  namespace: homelab\ndata:\n  value: {value}\n"
CLUSTER_VARS = """\
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
secretGenerator:
- name: homelab-cluster-vars
  namespace: flux-system
"""


@pytest.fixture
def inputs(tmp_path):
    """A fixture `secrets/` directory and shared vars, as gate keyword arguments."""
    for name in ("domain", "email"):
        path = secret_store.value_file(name, tmp_path)
        path.parent.mkdir(exist_ok=True)
        path.touch()
    estate_vars = tmp_path / "estate-vars.yml"
    estate_vars.write_text(f"domain: {DOMAIN}\n")
    inventory = Inventory(
        estate_vars=estate_vars,
        k8s_vars=tmp_path / "k8s-vars.yml",
        host_vars=tmp_path / "hosts",
    )
    return {"secrets_dir": tmp_path, "inventory": inventory}


def _gates(tmp_path, inputs, files, published=("headlamp",), kinds=()):
    out = tmp_path / "out"
    write_bundle(files, out)
    return bundle_gates.gates(out, list(published), kinds=kinds, **inputs)


def _headlamp(extra: Mapping[str, str] | None = None, host_domain: str = DOMAIN, **kw):
    return bundle(
        {"headlamp": {"ingressroute.yaml": route(host_domain), **(extra or {})}}, **kw
    )


def test_a_shell_reference_in_a_tag_without_post_build_is_clean(tmp_path, inputs):
    extra = {"configmap.yaml": CONFIGMAP.format(value='"${HOME}/x and $${email}"')}
    assert _gates(tmp_path, inputs, _headlamp(extra)) == []


def _deferring(substitutes: AbstractSet[str] = frozenset()):
    """headlamp with a deferred directory holding `${email}`: the second document of
    `flux/headlamp.yaml` is `headlamp-deferred`, judged against its own directory."""
    deferred = {"configmap.yaml": CONFIGMAP.format(value='"${email}"')}
    return bundle(
        {
            "headlamp": {"ingressroute.yaml": route(DOMAIN)},
            "headlamp-deferred": deferred,
        },
        substitutes=substitutes,
    )


def test_a_deferred_document_with_post_build_beside_the_cluster_vars_kind_is_clean(
    tmp_path, inputs
):
    files = _deferring(substitutes={"headlamp-deferred"})
    files |= bundle({"cluster-vars": {}})
    files["cluster/cluster-vars/kustomization.yaml"] = CLUSTER_VARS
    files["flux/kustomization.yaml"] = bundle({"headlamp": {}, "cluster-vars": {}})[
        "flux/kustomization.yaml"
    ]
    assert _gates(tmp_path, inputs, files, kinds={"cluster-vars"}) == []


def test_a_deferred_document_substituting_from_an_ungenerated_secret_is_flagged(
    tmp_path, inputs
):
    """The red half of the clean case above: the same bundle without the cluster-vars kind,
    so only the deferred document's `substituteFrom` can fail it."""
    assert _gates(tmp_path, inputs, _deferring(substitutes={"headlamp-deferred"})) == [
        "source: the Kustomization headlamp-deferred in flux/headlamp.yaml substitutes "
        "from Secret/homelab-cluster-vars, which no secretGenerator in the bundle makes"
    ]


def test_a_deferred_document_without_post_build_over_a_secret_key_is_flagged(
    tmp_path, inputs
):
    """The gate read only the file's first document and walked only `cluster/<tag>/`."""
    assert _gates(tmp_path, inputs, _deferring()) == [
        "source: cluster/headlamp-deferred/configmap.yaml holds ${email}, a secret's "
        "name, and the Kustomization headlamp-deferred in flux/headlamp.yaml has "
        "no postBuild"
    ]


def test_a_document_applying_a_path_outside_cluster_is_flagged(tmp_path, inputs):
    files = _headlamp()
    files["flux/headlamp.yaml"] = files["flux/headlamp.yaml"].replace(
        "path: ./cluster/headlamp", "path: ./cluster/../flux"
    )
    assert _gates(tmp_path, inputs, files) == [
        "source: could not examine the Kustomization headlamp in flux/headlamp.yaml: it "
        "applies './cluster/../flux', which is no directory under cluster/"
    ]


def test_a_published_tag_the_source_gate_cannot_examine_is_flagged(tmp_path, inputs):
    found = _gates(tmp_path, inputs, _headlamp(), published=("headlamp", "sonarr"))
    assert found == [
        "source: could not examine sonarr: it needs flux/sonarr.yaml and cluster/sonarr/"
    ]


@pytest.mark.parametrize(
    "host_domain",
    ["stub-domain", "example.org", "${domain}"],
    ids=["a secret's stub", "another literal host", "an unsubstituted placeholder"],
)
def test_a_route_that_ends_in_anything_else_is_flagged(tmp_path, inputs, host_domain):
    out = tmp_path / "out"
    write_bundle(_headlamp(host_domain=host_domain), out)
    found = bundle_gates.host(out, ["headlamp"], DOMAIN)
    assert (
        "host: IngressRoute/homelab/headlamp in cluster/headlamp/ingressroute.yaml routes "
        f"'headlamp.local.{host_domain}', which does not end in .{DOMAIN}"
    ) in found


def test_a_published_headlamp_with_no_local_route_is_flagged(tmp_path, inputs):
    files = bundle({"headlamp": {"configmap.yaml": CONFIGMAP.format(value="x")}})
    assert _gates(tmp_path, inputs, files) == [
        "host: IngressRoute/homelab/headlamp, the gate's named member while headlamp is "
        f"published, holds no Host rule ending in .local.{DOMAIN}"
    ]


def test_a_secrets_directory_with_no_secret_fails_every_gate(tmp_path, inputs):
    empty = tmp_path / "empty"
    assert _gates(tmp_path, {**inputs, "secrets_dir": empty}, _headlamp()) == [
        f"gates: {empty} names no secret"
    ]
