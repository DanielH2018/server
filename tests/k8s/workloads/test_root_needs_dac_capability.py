"""A root container that drops ALL capabilities adds a DAC capability back.

Root ignores file permission bits through the DAC_OVERRIDE capability. So uid 0 with
`drop: [ALL]` cannot read or write another uid's files, which is the reason those containers
run as root: loki-homelab's alloy reads syslog and auth.log at 640, and code-server's init
container writes a claim whose files belong to the pod uid.
"""

from collections.abc import Iterable

from _k8s_render import pod_spec, rendered_docs

# DAC_OVERRIDE is the read+write form; DAC_READ_SEARCH is read-only, enough for a log tailer.
_DAC_CAPS = {"DAC_OVERRIDE", "DAC_READ_SEARCH"}

_KNOWN_ROOT_SITES = {
    "loki-homelab/alloy",
    "code-server/seed-workspace-claim",
}


def root_dropping_all(docs: Iterable[tuple[str, str, dict]]) -> dict[str, bool]:
    """`<role>/<container>` -> adds a DAC capability, for each uid-0 container that drops ALL."""
    found = {}
    for role, _file, doc in docs:
        pod = pod_spec(doc)
        pod_uid = (pod.get("securityContext") or {}).get("runAsUser")
        for container in [*pod.get("initContainers", []), *pod.get("containers", [])]:
            context = container.get("securityContext") or {}
            capabilities = context.get("capabilities") or {}
            if context.get("runAsUser", pod_uid) == 0 and "ALL" in (
                capabilities.get("drop") or []
            ):
                added = set(capabilities.get("add") or [])
                found[f"{role}/{container['name']}"] = bool(added & _DAC_CAPS)
    return found


def test_no_manifest_runs_root_with_all_capabilities_dropped() -> None:
    found = root_dropping_all(rendered_docs())
    assert found.keys() >= _KNOWN_ROOT_SITES, sorted(found)
    weak = sorted(name for name, adds_dac in found.items() if not adds_dac)
    assert not weak, (
        "these containers run as root with `drop: [ALL]` and no DAC capability, so root cannot "
        "read or write another uid's files. Add DAC_OVERRIDE (read+write) or DAC_READ_SEARCH "
        f"(read-only), or do not run as root: {weak}"
    )


def test_root_dropping_all_with_no_dac_is_flagged() -> None:
    """The uid is the pod's, and a sibling's capability does not excuse the container."""
    drop = {"drop": ["ALL"]}
    pod = {
        "securityContext": {"runAsUser": 0},
        "containers": [
            {"name": "weak", "securityContext": {"capabilities": drop}},
            {
                "name": "sound",
                "securityContext": {"capabilities": {**drop, "add": ["DAC_OVERRIDE"]}},
            },
        ],
    }
    doc = {"kind": "Deployment", "spec": {"template": {"spec": pod}}}
    assert root_dropping_all([("a", "deployment.yaml", doc)]) == {
        "a/weak": False,
        "a/sound": True,
    }
