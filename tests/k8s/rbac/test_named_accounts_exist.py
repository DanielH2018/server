"""Every ServiceAccount a rendered object names is rendered too, or is the namespace's `default`.

The API server refuses each pod of a workload whose account is missing, and the workload's
Kustomization stays Ready while an older pod runs.

Run: uv run pytest tests/k8s/rbac/test_named_accounts_exist.py
"""

from collections.abc import Iterable, Iterator

from _k8s_render import rendered_docs


def _names(node: object) -> Iterator[str]:
    """Each `serviceAccountName` under `node`, at any depth."""
    if isinstance(node, dict):
        if isinstance(account := node.get("serviceAccountName"), str):
            yield account
        for value in node.values():
            yield from _names(value)
    elif isinstance(node, list):
        for value in node:
            yield from _names(value)


def _missing(docs: Iterable[dict]) -> set[tuple[str, str]]:
    """Each `(namespace, account)` a document names and none of `docs` creates."""
    held, named = set(), set()
    for doc in docs:
        meta = doc.get("metadata") or {}
        namespace = meta.get("namespace", "")
        if doc.get("kind") == "ServiceAccount":
            held.add((namespace, meta["name"]))
        named |= {(namespace, name) for name in _names(doc)}
    return {pair for pair in named - held if pair[1] != "default"}


def _deployment(account: str) -> dict:
    pod = {"serviceAccountName": account}
    return {
        "kind": "Deployment",
        "metadata": {"name": "airflow", "namespace": "homelab"},
        "spec": {"template": {"spec": pod}},
    }


def test_every_named_account_is_rendered():
    docs = [doc for _role, _tpl, doc in rendered_docs()]
    named = {name for doc in docs for name in _names(doc)}
    assert {"airflow-scheduler", "headlamp", "prometheus"} <= named
    assert _missing(docs) == set()


def test_an_account_no_document_creates_is_flagged():
    elsewhere = {
        "kind": "ServiceAccount",
        "metadata": {"name": "airflow-api", "namespace": "media"},
    }
    docs = [_deployment("airflow-api"), _deployment("default"), elsewhere]
    assert _missing(docs) == {("homelab", "airflow-api")}
