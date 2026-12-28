"""A root container that drops ALL capabilities adds DAC_OVERRIDE, or reads by group.

Root ignores file permission bits through a DAC capability. So uid 0 with `drop: [ALL]` reaches
only what its own uid and groups allow, and a container that runs as root for another uid's files
needs one of the two. code-server's init container writes a claim whose files belong to the pod
uid, so it adds DAC_OVERRIDE. loki-homelab's alloy only reads, and joins the group that owns the
files.

No container adds DAC_READ_SEARCH, which reaches further than the files a container mounts.
"""

from collections.abc import Iterable, Iterator

from _k8s_render import pod_spec, rendered_docs

# The root containers that read another uid's files through a group: the gid, and why.
_READS_BY_GROUP = {
    "loki-homelab/alloy": (4, "adm owns the hosts' syslog and auth.log at 640"),
}

_KNOWN_ROOT_SITES = {
    "loki-homelab/alloy",
    "code-server/seed-workspace-claim",
}


def _containers(
    docs: Iterable[tuple[str, str, dict]],
) -> Iterator[tuple[str, dict, dict]]:
    """(`<role>/<container>`, pod spec, container) for every container the docs run."""
    for role, _file, doc in docs:
        pod = pod_spec(doc)
        for container in [*pod.get("initContainers", []), *pod.get("containers", [])]:
            yield f"{role}/{container['name']}", pod, container


def root_dropping_all(docs: Iterable[tuple[str, str, dict]]) -> dict[str, bool]:
    """`<role>/<container>` -> reaches other uids' files, for each uid-0 container dropping ALL."""
    found = {}
    for name, pod, container in _containers(docs):
        pod_context = pod.get("securityContext") or {}
        context = container.get("securityContext") or {}
        capabilities = context.get("capabilities") or {}
        if context.get("runAsUser", pod_context.get("runAsUser")) == 0 and "ALL" in (
            capabilities.get("drop") or []
        ):
            by_group = name in _READS_BY_GROUP and _READS_BY_GROUP[name][0] in (
                pod_context.get("supplementalGroups") or []
            )
            found[name] = by_group or "DAC_OVERRIDE" in (capabilities.get("add") or [])
    return found


def adding_read_search(docs: Iterable[tuple[str, str, dict]]) -> list[str]:
    """Each container, of any uid, that adds DAC_READ_SEARCH."""
    return sorted(
        name
        for name, _pod, container in _containers(docs)
        if "DAC_READ_SEARCH"
        in (
            ((container.get("securityContext") or {}).get("capabilities") or {}).get(
                "add"
            )
            or []
        )
    )


def test_no_manifest_runs_root_with_all_capabilities_dropped() -> None:
    found = root_dropping_all(rendered_docs())
    assert found.keys() >= _KNOWN_ROOT_SITES, sorted(found)
    weak = sorted(name for name, reaches in found.items() if not reaches)
    assert not weak, (
        "these containers run as root with `drop: [ALL]`, so they cannot reach another uid's "
        "files. Add DAC_OVERRIDE to write them, or join the group that reads them and name it "
        f"in _READS_BY_GROUP, or do not run as root: {weak}"
    )


def test_no_manifest_adds_dac_read_search() -> None:
    assert adding_read_search(rendered_docs()) == []


def test_alloy_keeps_its_storage_out_of_the_images_private_folder() -> None:
    """The image makes /var/lib/alloy 770 for its own user, which root by ownership cannot enter."""
    [alloy] = [
        container
        for name, _pod, container in _containers(rendered_docs())
        if name == "loki-homelab/alloy"
    ]
    paths = [mount["mountPath"] for mount in alloy["volumeMounts"]]
    [storage] = [
        arg.partition("=")[2]
        for arg in alloy["args"]
        if arg.startswith("--storage.path=")
    ]
    assert storage in paths
    assert not [path for path in paths if path.startswith("/var/lib/alloy/")]


def _deployment(*containers: dict, groups: tuple[int, ...] = ()) -> list:
    pod = {
        "securityContext": {"runAsUser": 0, "supplementalGroups": list(groups)},
        "containers": list(containers),
    }
    doc = {"kind": "Deployment", "spec": {"template": {"spec": pod}}}
    return [("loki-homelab", "deployment.yaml", doc)]


def _container(name: str, *add: str) -> dict:
    capabilities = {"drop": ["ALL"], "add": list(add)}
    return {"name": name, "securityContext": {"capabilities": capabilities}}


def test_root_dropping_all_with_no_dac_is_flagged() -> None:
    """The uid is the pod's, and a sibling's capability does not excuse the container."""
    docs = _deployment(_container("weak"), _container("sound", "DAC_OVERRIDE"))
    assert root_dropping_all(docs) == {
        "loki-homelab/weak": False,
        "loki-homelab/sound": True,
    }


def test_a_named_group_reader_without_its_group_is_flagged() -> None:
    alloy = _container("alloy")
    assert root_dropping_all(_deployment(alloy, groups=(4,))) == {
        "loki-homelab/alloy": True
    }
    assert root_dropping_all(_deployment(alloy)) == {"loki-homelab/alloy": False}


def test_a_container_adding_dac_read_search_is_flagged() -> None:
    docs = _deployment(
        _container("reader", "DAC_READ_SEARCH"), _container("writer", "DAC_OVERRIDE")
    )
    assert adding_read_search(docs) == ["loki-homelab/reader"]
