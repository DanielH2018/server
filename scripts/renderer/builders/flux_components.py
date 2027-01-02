"""Fits the vendored Flux install to this cluster's workload guards, for the flux role's builder.

The flux role vendors `flux install --export` unedited in `k8s/roles/flux/files/`, so a
regeneration diffs as upstream's change alone. The fleet guards in `tests/k8s/` then
read the rendered Deployments, and upstream's differ from them in four ways.
`flux_components` closes each one at render time, sets the controller flags the role names, and
narrows upstream's cluster-wide grants:

- the role's `flux_pod_patch` is merged into every Deployment, for the uid pin,
  `enableServiceLinks` and `revisionHistoryLimit`;
- a Deployment that leaves its strategy implicit gets `RollingUpdate`, and a stated one, such
  as source-controller's `Recreate`, is kept;
- each pod runs at the class the `flux` entry's tier names, never upstream's
  `system-cluster-critical`;
- each generic volume name (`data`, `tmp`, `temp`) is prefixed with its Deployment's name, in
  `volumes` and in every container's `volumeMounts`;
- each flag in `controller_args` is set on its Deployment's first container, replacing any
  value upstream passes for the same flag;
- each Deployment's entry in `controller_resources` is merged into its first container's
  `resources`, so one controller's request or limit moves without a hand edit to the vendored file;
- a first container whose env sets `TUF_ROOT` gets a memory-backed emptyDir mounted at that
  path, and `SIGSTORE_NO_CACHE=true`. source-controller keeps Sigstore's TUF cache there. On
  the disk-backed `tmp` emptyDir, a file truncated by an unclean node shutdown survives the
  container's restart, and every signature check fails until the pod is deleted. A tmpfs is
  empty after any reboot, but it belongs to the pod, so a container restart with the node up
  keeps it. sigstore-go writes its TUF metadata through a temp file and a rename, so a
  process crash cannot truncate it. The legacy sigstore/sigstore TUF client, which keyless
  verification also runs, writes its target files in place and does not refetch a damaged
  one. `SIGSTORE_NO_CACHE` keeps that client's cache in process memory; sigstore-go does not
  read the variable;
- each ClusterRoleBinding keeps only the accounts of a controller the install runs, less those in
  `own_role`, whose rights the role's builder grants inside the namespace.

A merge patch can neither replace nor rename one item of a list, so the flags, the rename,
the TUF mount and its env var are code rather than patch data. Each renamed item is written with `name` as its first
key.
"""

import copy

import yaml
from lib import yaml_fast
from renderer.builders.role import Manifest
from renderer.renderer_lib.manifest_yaml import GO_YAML_NON_STRING

# Sigstore's TUF metadata and trusted root total tens of KiB; the limit only bounds a runaway.
_TUF_CACHE = {"medium": "Memory", "sizeLimit": "16Mi"}


class _Loader(yaml_fast.Loader):
    """SafeLoader that refuses a plain scalar PyYAML and go-yaml read as different types."""


def _construct_str(loader: yaml.SafeLoader, node: yaml.ScalarNode) -> str:
    value = loader.construct_scalar(node)
    # A plain scalar's style is None from PyYAML's parser and "" from libyaml's.
    if not node.style and GO_YAML_NON_STRING.fullmatch(value):
        raise ValueError(
            f"the vendored install holds the plain scalar {value!r}, which PyYAML reads as "
            "a string and go-yaml does not, so the render would quote it into one"
        )
    return value


_Loader.add_constructor("tag:yaml.org,2002:str", _construct_str)


def _merge(base: dict, patch: dict) -> None:
    """Merge `patch` into `base` in place: a dict merges key by key, any other value replaces."""
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = copy.deepcopy(value)


def _named_first(item: dict, name: str) -> dict:
    """`item` with its `name` replaced by `name`, written as the first key."""
    return {"name": name, **{k: v for k, v in item.items() if k != "name"}}


def _keep_sigstore_cache_in_memory(deployment: str, pod: dict) -> None:
    """Keep the first container's Sigstore TUF cache in memory, if it sets `TUF_ROOT`.

    Mounts a memory-backed emptyDir at `TUF_ROOT` and sets `SIGSTORE_NO_CACHE=true`.
    """
    container = pod["containers"][0]
    root = next(
        (e.get("value") for e in container.get("env", []) if e["name"] == "TUF_ROOT"),
        None,
    )
    if root is None:
        return
    volume = f"{deployment}-tuf"
    pod.setdefault("volumes", []).append({"name": volume, "emptyDir": dict(_TUF_CACHE)})
    container.setdefault("volumeMounts", []).append({"name": volume, "mountPath": root})
    container["env"] = [e for e in container["env"] if e["name"] != "SIGSTORE_NO_CACHE"]
    container["env"].append({"name": "SIGSTORE_NO_CACHE", "value": "true"})


def _set_args(container: dict, flags: list[str]) -> None:
    """Set each `--name=value` in `flags` on `container`, replacing the same flag's old value."""
    args = list(container.get("args", []))
    for flag in flags:
        name = flag.split("=", 1)[0] + "="
        args = [a for a in args if not a.startswith(name)] + [flag]
    container["args"] = args


def flux_components(
    text: str,
    pod_patch: dict,
    priority_class: str,
    volume_suffixes: dict,
    controller_args: dict | None = None,
    controller_resources: dict | None = None,
    own_role: frozenset[str] = frozenset(),
) -> list[Manifest]:
    """The documents of the vendored install `text`, with every Deployment fitted to the guards.

    Args:
        text: The vendored multi-document manifest.
        pod_patch: A Deployment-shaped merge patch applied to every Deployment.
        priority_class: The PriorityClass every controller pod runs at.
        volume_suffixes: Upstream volume name to the suffix its renamed volume takes after
            `<deployment name>-`.
        controller_args: Deployment name to the `--name=value` flags set on its first
            container.
        controller_resources: Deployment name to a `resources` merge patch for its first
            container, such as `{requests: {memory: 192Mi}}`.
        own_role: The controllers no ClusterRoleBinding may name.

    Returns:
        The documents in their vendored order, with only the Deployments and the
        ClusterRoleBindings changed.

    Raises:
        ValueError: The text holds no Deployment, or a Deployment mounts a volume that
            `volume_suffixes` does not name. An unnamed volume is a regeneration that added
            one, and rendering it unrenamed would trip the volume-name guard much later.
            Or `controller_args`, `controller_resources` or `own_role` names a Deployment
            the install does not hold, so it would silently change nothing. Or the text
            holds a plain scalar that only go-yaml reads as a number or a bool.
    """
    controller_args = controller_args or {}
    controller_resources = controller_resources or {}
    docs = [doc for doc in yaml.load_all(str(text), Loader=_Loader) if doc is not None]
    deployments = [doc for doc in docs if doc.get("kind") == "Deployment"]
    if not deployments:
        raise ValueError(
            "the vendored install holds no Deployment, so no controller would run"
        )
    controllers = {d["metadata"]["name"] for d in deployments}
    if unknown := sorted(
        (set(controller_args) | set(controller_resources) | own_role) - controllers
    ):
        raise ValueError(
            f"controller args, resources or own_role name {unknown}, which the vendored "
            "install holds no Deployment for"
        )
    for doc in docs:
        if doc["kind"] == "ClusterRoleBinding":
            doc["subjects"] = [
                s for s in doc["subjects"] if s["name"] in controllers - own_role
            ]
    for deployment in deployments:
        name = deployment["metadata"]["name"]
        _merge(deployment, pod_patch)
        spec = deployment["spec"]
        spec.setdefault("strategy", {"type": "RollingUpdate"})
        pod = spec["template"]["spec"]
        pod["priorityClassName"] = priority_class
        renames = {}
        for volume in pod.get("volumes", []):
            if volume["name"] not in volume_suffixes:
                raise ValueError(
                    f"{name} mounts volume {volume['name']!r}, which the volume suffixes "
                    f"do not name ({sorted(volume_suffixes)}). Add its suffix to the role's "
                    "defaults"
                )
            renames[volume["name"]] = f"{name}-{volume_suffixes[volume['name']]}"
        if "volumes" in pod:
            pod["volumes"] = [
                _named_first(v, renames[v["name"]]) for v in pod["volumes"]
            ]
        if name in controller_args:
            _set_args(pod["containers"][0], controller_args[name])
        if name in controller_resources:
            _merge(
                pod["containers"][0].setdefault("resources", {}),
                controller_resources[name],
            )
        for container in pod.get("initContainers", []) + pod["containers"]:
            if "volumeMounts" in container:
                container["volumeMounts"] = [
                    _named_first(m, renames[m["name"]])
                    for m in container["volumeMounts"]
                ]
        _keep_sigstore_cache_in_memory(name, pod)
    return docs
