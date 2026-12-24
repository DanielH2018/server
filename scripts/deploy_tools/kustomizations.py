"""Fields of a Kustomization as `kubectl get -o json` lists it: origin commit, Ready, edges.

`promote.py land-wait` reads them off the live list (`wait.py`), and `verify` and the chained
timeout read the `dependsOn` graph off a bundle's documents in the same shape. Every reader
tolerates a malformed item, because the list comes from the cluster.

Run: imported only. `uv run pytest scripts/deploy_tools/tests/promote/test_promote_land_wait.py`
"""

import re

from lib.k8s_conditions import NO_CONDITION, ConditionStatus, parse_conditions

REVISION = re.compile(r"master@sha1:([0-9a-f]{40})")


def origin_commit(kustomization: dict) -> str | None:
    """The commit `status.lastAppliedOriginRevision` names, or None for any other value.

    Only the `master@sha1:<40 hex>` form names a commit. `status.lastAppliedRevision` holds
    `<tag>@sha256:<digest>`, which no git command takes, so it is never read (contract C6).
    """
    status = kustomization.get("status")
    revision = (
        status.get("lastAppliedOriginRevision") if isinstance(status, dict) else None
    )
    match = REVISION.fullmatch(revision) if isinstance(revision, str) else None
    return match.group(1) if match else None


def is_ready(kustomization: dict) -> bool:
    """Whether the Kustomization's `Ready` condition reads `True`."""
    ready = parse_conditions(kustomization).get("Ready", NO_CONDITION)
    return ready.status is ConditionStatus.TRUE


def health_check_failed(kustomization: dict) -> bool:
    """Whether the Kustomization's last health check ran to an end and failed.

    A kustomize-controller that stops mid-check reports `context canceled`, which judges
    nothing. The stop can cancel its last status write too, and then `Ready` stays `Unknown`,
    as it does while the next controller runs the check again.
    """
    ready = parse_conditions(kustomization).get("Ready", NO_CONDITION)
    return (
        ready.status is ConditionStatus.FALSE
        and ready.reason == "HealthCheckFailed"
        and not ready.message.endswith("context canceled")
    )


def kustomization_name(kustomization: dict) -> str:
    """`metadata.name`, or '' when the item carries none."""
    metadata = kustomization.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    return name if isinstance(name, str) else ""


def kustomization_graph(items: list[dict]) -> tuple[dict[str, list[str]], set[str]]:
    """Each Kustomization's `dependsOn` names, and the names that are suspended."""
    depends_on: dict[str, list[str]] = {}
    suspended: set[str] = set()
    for item in items:
        name = kustomization_name(item)
        if not name:
            continue
        spec = item.get("spec")
        spec = spec if isinstance(spec, dict) else {}
        deps = spec.get("dependsOn")
        depends_on[name] = [
            d["name"]
            for d in (deps if isinstance(deps, list) else [])
            if isinstance(d, dict) and isinstance(d.get("name"), str)
        ]
        if spec.get("suspend") is True:
            suspended.add(name)
    return depends_on, suspended
