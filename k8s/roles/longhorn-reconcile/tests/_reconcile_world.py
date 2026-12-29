"""The fixture API server and builders the longhorn-reconcile script tests share.

Not a test module: `test_longhorn_reconcile.py` and the cases beside it import this. `World`
answers the script's reads from dicts, applies its merge patches the way the API server does (a
patch of `metadata.labels`, `metadata.annotations` and `spec`), and records every call. Any
other call fails the test. `refuse_limit` refuses a patch of `spec.snapshotMaxSize` alone, as
Longhorn's webhook does.
"""

from collections.abc import Mapping

from flux_job_kube import Kube

NS = "longhorn-system"
VOLUMES = f"/apis/longhorn.io/v1beta2/namespaces/{NS}/volumes"
P = "recurring-job-group.longhorn.io/"

TIERS = {
    "r2": ["homelab/traefik-acme"],
    "weekly": {
        "homelab/sonarr-config": 3,
        "homelab/radarr-config": 5,
        "homelab/zot-data": 3,
    },
    "nobackup": ["homelab/crowdsec-db"],
}


def _volume(
    name: str,
    claim: str,
    *groups: str,
    extra: Mapping | None = None,
    target: str | None = None,
    state: str | None = None,
    workloads: tuple[tuple[str, str], ...] = (),
    size: int | None = None,
    limit: str | None = None,
) -> dict:
    """A Volume CR. `workloads` are `(workloadType, podStatus)` pairs; `state` is `status.state`.

    `size` is `spec.size` and `limit` is `spec.snapshotMaxSize`.
    """
    namespace, pvc = claim.split("/")
    labels = {f"{P}{group}": "enabled" for group in groups}
    labels.update(extra or {})
    kubernetes: dict = {"namespace": namespace, "pvcName": pvc}
    if workloads:
        kubernetes["workloadsStatus"] = [
            {"workloadName": f"w{i}", "workloadType": kind, "podStatus": pod}
            for i, (kind, pod) in enumerate(workloads)
        ]
    status: dict = {"kubernetesStatus": kubernetes}
    if state is not None:
        status["state"] = state
    volume: dict = {"metadata": {"name": name, "labels": labels}, "status": status}
    if target is not None:
        volume["spec"] = {"backupTargetName": target}
    if size is not None:
        volume.setdefault("spec", {})["size"] = str(size)
    if limit is not None:
        volume.setdefault("spec", {})["snapshotMaxSize"] = limit
    return volume


def _pvc(claim: str, storage_class: str, volume: str | None = None) -> dict:
    namespace, name = claim.split("/")
    spec = {"storageClassName": storage_class}
    if volume is not None:
        spec["volumeName"] = volume
    return {"metadata": {"namespace": namespace, "name": name}, "spec": spec}


class World(Kube):
    """A fixture API server: Volume CRs and PVCs."""

    def __init__(self, volumes, pvcs):
        super().__init__("https://api", "token")
        self.volumes = {v["metadata"]["name"]: v for v in volumes}
        self.pvcs = pvcs
        self.calls: list[tuple[str, str]] = []
        self.fail: dict[tuple[str, str], int] = {}
        self.refuse_limit = False

    def call(self, method, path, body=None):
        self.calls.append((method, path))
        if (method, path) in self.fail:
            return self.fail[(method, path)], {"message": "refused"}
        if method == "GET" and path == VOLUMES:
            return 200, {"items": list(self.volumes.values())}
        if method == "GET" and path == "/api/v1/persistentvolumeclaims":
            return 200, {"items": self.pvcs}
        if method == "PATCH" and path.startswith(VOLUMES + "/"):
            assert body is not None
            if self.refuse_limit and "snapshotMaxSize" in body.get("spec", {}):
                return 400, {"message": "refused"}
            volume = self.volumes[path.rsplit("/", 1)[1]]
            labels = volume["metadata"]["labels"]
            for key, value in body.get("metadata", {}).get("labels", {}).items():
                if value is None:
                    labels.pop(key, None)
                else:
                    labels[key] = value
            volume["metadata"].setdefault("annotations", {}).update(
                body.get("metadata", {}).get("annotations", {})
            )
            volume.setdefault("spec", {}).update(body.get("spec", {}))
            return 200, {}
        raise AssertionError(f"unexpected call {method} {path}")

    def writes(self) -> list[tuple[str, str]]:
        return [call for call in self.calls if call[0] == "PATCH"]


# Each claim's StorageClass, for the `longhorn`-class return-to-default case.
PVC_CLASS = {
    "homelab/crowdsec-db": "longhorn",
    "homelab/sonarr-config": "longhorn",
    "homelab/radarr-config": "longhorn",
    "homelab/prometheus-data": "longhorn-nobackup",
    "homelab/zot-data": "longhorn-nobackup",
    "homelab/authelia-config": "longhorn",
    "homelab/orphan": "longhorn",
    "homelab/traefik-acme": "longhorn",
}
