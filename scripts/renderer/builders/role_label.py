"""The label `homelab/role: <service>` on every object a role renders.

`kubectl apply --prune -l homelab/role=<service>` prunes an armed role's dropped objects.
The selector does two jobs there. It decides which live
objects the prune may delete, and it also FILTERS THE APPLY: kubectl applies only the
documents in the directory that carry the label and skips the rest without a word. So every
document an armed role stages must carry the label, its Secrets and claims included, or the
deploy stops applying that object while still reporting green.

`scripts/renderer/builders/role.py:texts` stamps it on each document a builder returns, so
no builder writes the label itself. An empty file is refused: a file whose render holds no
object would leave the prune deleting every live object it used to declare.

Only `metadata.labels` changes. A Deployment's `spec.selector` and pod-template labels stay as
built, so labelling a workload rolls no pods and touches no Service selector.
"""

ROLE_LABEL = "homelab/role"


def label_documents(docs: list, role: str) -> None:
    """Set `metadata.labels["homelab/role"] = role` on every document of `docs`, in place.

    Raises:
        ValueError: `docs` is empty, a document is not a Kubernetes object, or a document
            already carries the label with a different value. The last one would hand that
            object to another role's prune.
    """
    if not role:
        raise ValueError("needs the role name to stamp")
    if not docs:
        raise ValueError(
            f"a manifest for {role} rendered no document. Pruning after an empty render "
            "would delete every live object the file used to declare, so the render is "
            "refused before the apply"
        )
    for doc in docs:
        if not isinstance(doc, dict) or "kind" not in doc:
            raise ValueError(
                f"a manifest for {role} rendered a document with no `kind`, which "
                "is not a Kubernetes object"
            )
        metadata = doc.get("metadata")
        if not isinstance(metadata, dict):
            metadata = doc["metadata"] = {}
        labels = metadata.get("labels")
        if not isinstance(labels, dict):
            labels = metadata["labels"] = {}
        held = labels.get(ROLE_LABEL)
        if held is not None and held != role:
            raise ValueError(
                f"{doc['kind']}/{metadata.get('name', '?')} already carries "
                f"{ROLE_LABEL}={held}, and {role} renders it. Two roles labelling one "
                "object would let either role's prune delete it"
            )
        labels[ROLE_LABEL] = role
