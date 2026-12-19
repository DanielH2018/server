"""Every role that takes snapshots restores its own replicas, or a revert leaves it at zero."""

from lib import yaml_fast
from lib.json_types import as_object
from _k8s_render import rendered_docs
from lib.repo_paths import REPO


def _snapshot_roles() -> dict[str, list[str]]:
    """Every role that opts into a pre-deploy snapshot, and the claims it declares."""
    roles = {}
    for defaults in sorted((REPO / "k8s/roles").glob("*/defaults/main.yml")):
        role_defaults: dict = as_object(
            yaml_fast.safe_load(defaults.read_text()) or {}, "defaults/main.yml"
        )
        declared = role_defaults.get("k8s_autodeploy_snapshot_pvcs")
        if declared:
            roles[defaults.parents[1].name] = declared
    return roles


def test_every_snapshot_role_restores_its_own_replicas() -> None:
    """`scripts/backup/volume_revert.py` scales to zero and never scales back.

    It scales every Deployment that mounts a declared claim. That is only correct because the
    apply which follows restores the workload, and it restores it only if the role itself
    renders a Deployment mounting each declared claim, with an **explicit replica count**.

    Nothing else in the repo enforces that. A role that opts into a snapshot but mounts the claim
    from a StatefulSet, or omits `replicas:` and inherits the API server's default, would leave
    its service at zero replicas after a rollback — the outage the rollback was meant to end.
    This is the executable version of a sentence that otherwise lives only in a comment.
    """
    # fact: k8s/roles/navidrome/CLAUDE.md#Parking it again
    roles = _snapshot_roles()
    # A floor, only a sanity check on the reader; the guard below is the loop.
    assert len(roles) >= 13, (
        f"only found {len(roles)} snapshot roles; the reader is broken"
    )

    mounting: dict[tuple[str, str], list[dict]] = {}
    for role, _tpl, doc in rendered_docs():
        if role in roles and doc.get("kind") == "Deployment":
            pod = doc.get("spec", {}).get("template", {}).get("spec", {})
            for volume in pod.get("volumes") or []:
                claim = (volume.get("persistentVolumeClaim") or {}).get("claimName")
                if claim:
                    mounting.setdefault((role, claim), []).append(doc)

    for role, claims in sorted(roles.items()):
        for claim in claims:
            docs = mounting.get((role, claim), [])
            assert docs, (
                f"{role} snapshots {claim} but renders no Deployment mounting it. "
                f"scripts/backup/volume_revert.py scales the claim's Deployments to zero and "
                f"does not scale them back, so this service would stay down after a rollback."
            )
            for doc in docs:
                replicas = doc.get("spec", {}).get("replicas")
                name = doc.get("metadata", {}).get("name")
                assert isinstance(replicas, int) and replicas >= 1, (
                    f"{role}'s Deployment {name} has replicas={replicas!r}. It must be an "
                    f"explicit count of at least one: the apply after a revert is what brings "
                    f"the workload back."
                )
