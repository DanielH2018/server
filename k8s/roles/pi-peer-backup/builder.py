"""pi-peer-backup's render while the role retires: its claim, and no other object."""

from renderer.builders.role import Context, Manifest


def manifests(_ctx: Context) -> dict[str, list[Manifest]]:
    return {}


def verify(_ctx: Context) -> dict[str, list[Manifest]]:
    """Keep `pi-peer-backup-verify` with no object, so its inventory prune deletes the gate Job.

    Without this function the Kustomization leaves the bundle, and its `deletionPolicy: Orphan`
    leaves the Job behind (docs/deploy/flux-deploy-plane.md, *Retiring a flux-owned service*).
    """
    return {"job.yaml": []}
