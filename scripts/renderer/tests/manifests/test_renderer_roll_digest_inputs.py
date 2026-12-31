"""A Job that carries a roll digest is renamed by every ConfigMap and Secret the pod names.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_roll_digest_inputs.py
"""

import ast

import pytest
from _k8s_render import rendered_role_docs

from lib.k8s_roles import K8S_ROLES
from lib.repo_paths import BUILDER_FILE
from renderer.renderer_lib.restart import pod_references

# The cluster's own ConfigMap, which no render emits.
CLUSTER_OWNED = {("ConfigMap", "kube-root-ca.crt")}

# Each role's Deployment count, the builder function that computes its digest, and each file
# holding an input the pods name, mapped to the text by which that function reads it.
ROLES = {
    "crowdsec": (
        1,
        "verify",
        {
            "config-secret.yaml": 'docs["config-secret.yaml"]',
            "home-ips-configmap.yaml": 'docs["home-ips-configmap.yaml"]',
            "jobs-configmap.yaml": 'docs["jobs-configmap.yaml"]',
        },
    ),
    "pihole": (
        2,
        "verify",
        {
            "configmap.yaml": 'docs["configmap.yaml"]',
            "secret.yaml": 'docs["secret.yaml"]',
        },
    ),
    "qbittorrent": (
        1,
        "roll_digest8",
        {
            "configmap-netns-reset.yaml": "netns_reset(ctx)",
            "mullvad-account-secret.yaml": "POD_SECRETS,",
            "secret.yaml": "POD_SECRETS,",
        },
    ),
}


def _definition(source: str, name: str) -> ast.stmt:
    (node,) = [
        node
        for node in ast.parse(source).body
        if getattr(node, "name", None) == name
        or isinstance(node, ast.Assign)
        and [t.id for t in node.targets if isinstance(t, ast.Name)] == [name]
    ]
    return node


@pytest.mark.parametrize("role", ROLES)
def test_every_input_a_pod_names_is_one_its_roll_digest_reads(role):
    """An input the pod gains moves `checksum/restart`, so the digest must read it too."""
    pods, function, inputs = ROLES[role]
    docs = [(name, doc) for _, name, doc in rendered_role_docs(role)]
    deployments = [doc for _, doc in docs if doc["kind"] == "Deployment"]
    assert len(deployments) == pods
    refs = {
        ref for doc in deployments for ref in pod_references(doc["spec"]["template"])
    } - CLUSTER_OWNED
    files = {(doc["kind"], doc["metadata"]["name"]): name for name, doc in docs}
    assert {files[ref] for ref in refs} == set(inputs)
    source = (K8S_ROLES / role / BUILDER_FILE).read_text()
    digest = ast.get_source_segment(source, _definition(source, function))
    assert digest
    assert {name for name, read in inputs.items() if read not in digest} == set()
    if role == "qbittorrent":
        declared = _definition(source, "POD_SECRETS")
        assert isinstance(declared, ast.Assign)
        named = {name for kind, name in refs if kind == "Secret"}
        assert named == set(ast.literal_eval(declared.value))
