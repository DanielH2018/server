"""The fixture API server and builders the longhorn-seed tests share.

Not a test module. `World` answers the script's lists from dicts, stores what it creates the way
the API server does (409 on a name it holds), and records every call. Any other call fails the
test.
"""

from collections.abc import Collection, Mapping

import longhorn_seed as ls

NS = "longhorn-system"
BASE = f"/apis/longhorn.io/v1beta2/namespaces/{NS}"
P = "recurring-job-group.longhorn.io/"
JOBS = [
    {"metadata": {"name": "daily-backup"}, "spec": {"groups": ["default"]}},
    {
        "metadata": {"name": "weekly-backup-d3"},
        "spec": {"groups": ["weekly-backup-d3"]},
    },
]
NOW_STAMP = "2026-12-20T12:00:00Z"


def volume(name: str, claim: str, *groups: str, target: str | None = None) -> dict:
    namespace, pvc = claim.split("/")
    item: dict = {
        "metadata": {"name": name, "labels": {f"{P}{g}": "enabled" for g in groups}},
        "status": {"kubernetesStatus": {"namespace": namespace, "pvcName": pvc}},
    }
    if target is not None:
        item["spec"] = {"backupTargetName": target}
    return item


def backup(
    name: str,
    volume_name: str,
    created: str = "2026-12-19T00:00:00Z",
    state: str = "Completed",
    target_name: str = "default",
) -> dict:
    return {
        "metadata": {
            "name": name,
            "creationTimestamp": created,
            "labels": {"backup-target": target_name},
        },
        "status": {"volumeName": volume_name, "state": state},
    }


def target(name: str, url: str = "s3://bucket@us/", available: bool = True) -> dict:
    return {
        "metadata": {"name": name},
        "spec": {"backupTargetURL": url},
        "status": {"available": available},
    }


class World(ls.Kube):
    """A fixture API server holding Longhorn CRs."""

    def __init__(self, volumes, backups=(), targets=None, stuck: Collection[str] = ()):
        super().__init__("https://api", "token")
        self.lists: dict[str, list[dict]] = {
            "volumes": list(volumes),
            "backups": list(backups),
            "backuptargets": [target("default")] if targets is None else list(targets),
            "recurringjobs": list(JOBS),
        }
        self.snapshots: dict[str, dict] = {}
        self.stuck = stuck
        self.calls: list[tuple[str, str]] = []
        self.fail: dict[tuple[str, str], int] = {}

    def call(
        self, method: str, path: str, body: Mapping | None = None
    ) -> tuple[int, dict]:
        self.calls.append((method, path))
        manifest = dict(body or {})
        if (method, path) in self.fail:
            return self.fail[(method, path)], {"message": "refused"}
        resource = path.removeprefix(BASE + "/")
        if method == "GET" and resource in self.lists:
            return 200, {"items": self.lists[resource]}
        if method == "GET" and resource == "snapshots":
            items = [self._snapshot(name) for name in self.snapshots]
            return 200, {"items": items}
        if method == "GET" and resource.startswith("snapshots/"):
            name = resource.removeprefix("snapshots/")
            if name not in self.snapshots:
                return 404, {"message": "not found"}
            return 200, self._snapshot(name)
        if method == "POST" and resource == "snapshots":
            name = manifest["metadata"]["name"]
            if name in self.snapshots:
                return 409, {"message": "already exists"}
            self.snapshots[name] = manifest
            return 201, manifest
        if method == "POST" and resource == "backups":
            name = manifest["metadata"]["name"]
            if any(b["metadata"]["name"] == name for b in self.lists["backups"]):
                return 409, {"message": "already exists"}
            stamped = dict(manifest["metadata"], creationTimestamp=NOW_STAMP)
            self.lists["backups"].append(dict(manifest, metadata=stamped))
            return 201, manifest
        raise AssertionError(f"unexpected call {method} {path}")

    def _snapshot(self, name: str) -> dict:
        stored = self.snapshots[name]
        status = {"readyToUse": name not in self.stuck, **stored.get("status", {})}
        return {
            "metadata": {"name": name},
            "spec": stored.get("spec", {}),
            "status": status,
        }

    def creates(self) -> list[tuple[str, str]]:
        return [call for call in self.calls if call[0] == "POST"]
