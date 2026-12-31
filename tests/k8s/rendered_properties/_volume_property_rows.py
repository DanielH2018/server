"""Rendered-manifest property rows about a pod's volumes and what they leave writable.

`test_rendered_properties.py` runs these rows beside its own. The rules for what makes a row are in
its docstring.
"""

from types import MappingProxyType

from _k8s_render import pod_spec
from _property_table import Property
from _workload_property_rows import POD_KINDS, unwritable_paths_offence

_FLUX_CONTROLLERS = (
    "source-controller",
    "kustomize-controller",
    "notification-controller",
)

PIHOLE_INSTANCES = frozenset({"pihole", "pihole-2"})
UNBOUND_RUN_DIR = "/var/unbound"


def _pihole_instances(role: str, tpl: str, doc: dict):
    if role == "pihole" and doc.get("kind") == "Deployment":
        yield doc["metadata"]["name"], doc


def _unbound_run_dir_offence(role: str, doc: dict) -> str | None:
    if offence := unwritable_paths_offence(
        doc, "unbound", frozenset({UNBOUND_RUN_DIR})
    ):
        return offence
    spec = pod_spec(doc)
    unbound = next(c for c in spec["containers"] if c["name"] == "unbound")
    run_volume = next(
        m["name"] for m in unbound["volumeMounts"] if m["mountPath"] == UNBOUND_RUN_DIR
    )
    seeds = [
        init
        for init in spec.get("initContainers", [])
        for m in init.get("volumeMounts", [])
        if m["name"] == run_volume and not m.get("readOnly")
    ]
    if not seeds:
        return (
            f"no init container writes {UNBOUND_RUN_DIR}, so unbound starts with no root "
            "hints or trust anchor"
        )
    if not all("-f" in seed["command"] for seed in seeds):
        return (
            f"the init container that seeds {UNBOUND_RUN_DIR} copies without `-f`, so it fails "
            "when the pod seeds again over the anchor unbound rewrote"
        )
    return None


def _pihole_pod(
    run_volume: dict, init_mounts: list[dict], command: tuple[str, ...] = ("cp", "-f")
) -> dict:
    """A pihole Deployment whose unbound mounts `run_volume` at its run directory."""
    return {
        "metadata": {"name": "pihole"},
        "spec": {
            "template": {
                "spec": {
                    "volumes": [{"name": "unbound-run", **run_volume}],
                    "initContainers": [
                        {
                            "name": "unbound-seed",
                            "command": list(command),
                            "volumeMounts": init_mounts,
                        }
                    ],
                    "containers": [
                        {
                            "name": "unbound",
                            "securityContext": {"readOnlyRootFilesystem": True},
                            "volumeMounts": [
                                {"name": "unbound-run", "mountPath": UNBOUND_RUN_DIR}
                            ],
                        }
                    ],
                }
            }
        },
    }


_SEED_MOUNT = {"name": "unbound-run", "mountPath": UNBOUND_RUN_DIR}


def _fs_group_pods(role: str, tpl: str, doc: dict):
    if doc.get("kind") not in POD_KINDS:
        return
    context = pod_spec(doc).get("securityContext") or {}
    if "fsGroup" in context:
        yield f"{doc['kind']}/{doc['metadata']['name']}", context


def _fs_group_walk_offence(role: str, context: dict) -> str | None:
    if context.get("fsGroupChangePolicy") == "OnRootMismatch":
        return None
    return (
        f"sets fsGroup with fsGroupChangePolicy {context.get('fsGroupChangePolicy')!r}, so the "
        "kubelet re-chowns every file on the volume at each mount"
    )


def _slskd_deployment(role: str, tpl: str, doc: dict):
    if role == "slskd" and doc.get("kind") == "Deployment":
        yield doc["metadata"]["name"], doc


def _library_write_offence(role: str, doc: dict) -> str | None:
    spec = pod_spec(doc)
    for container in [*spec.get("initContainers", []), *spec["containers"]]:
        for mount in container.get("volumeMounts", []):
            if (
                mount["name"] == "media"
                and not mount.get("readOnly")
                and mount.get("subPath") != "torrents/slskd"
            ):
                return (
                    f"{container['name']} can write {mount.get('subPath', 'all')!r} of the "
                    "media volume, not `torrents/slskd` alone"
                )
    return None


def _slskd_pod(**media_mount: str | bool) -> dict:
    """An slskd Deployment whose one container mounts the media volume as given."""
    mount = {"name": "media", "mountPath": "/data", **media_mount}
    container = {"name": "slskd", "volumeMounts": [mount]}
    return {"spec": {"template": {"spec": {"containers": [container]}}}}


def _media_deployments(role: str, tpl: str, doc: dict):
    if doc.get("kind") == "Deployment" and any(
        v["name"] == "media" for v in pod_spec(doc).get("volumes", [])
    ):
        yield doc["metadata"]["name"], doc


def _other_media_claim_offence(role: str, doc: dict) -> str | None:
    [media] = [v for v in pod_spec(doc)["volumes"] if v["name"] == "media"]
    claim = media.get("persistentVolumeClaim", {}).get("claimName")
    if claim == "media-data":
        return None
    return f"its media volume is claim {claim!r}, not `media-data`"


def _media_pod(claim: str) -> dict:
    """A Deployment whose media volume is the claim `claim`."""
    volume = {"name": "media", "persistentVolumeClaim": {"claimName": claim}}
    return {"spec": {"template": {"spec": {"volumes": [volume]}}}}


def _tunnelled_pods(role: str, tpl: str, doc: dict):
    if doc.get("kind") == "Deployment" and any(
        c["name"] == "wireguard" for c in pod_spec(doc).get("initContainers", [])
    ):
        yield doc["metadata"]["name"], doc


def _shared_with_sidecar_offence(role: str, doc: dict) -> str | None:
    spec = pod_spec(doc)
    containers = [*spec["initContainers"], *spec["containers"]]
    [sidecar] = [c for c in containers if c["name"] == "wireguard"]
    mounted = {m["name"] for m in sidecar["volumeMounts"]}
    for container in containers:
        for mount in container.get("volumeMounts", []):
            if (
                container is not sidecar
                and mount["name"] in mounted
                and not mount.get("readOnly")
            ):
                return f"{container['name']} can write {mount['name']}, which wireguard mounts"
    return None


def _tunnelled_pod(app_volume: str, **mount: str) -> dict:
    """A pod whose sidecar mounts the volume `state` and whose app writes `app_volume`."""
    return {
        "metadata": {"name": "slskd"},
        "spec": {
            "template": {
                "spec": {
                    "initContainers": [
                        {"name": "wireguard", "volumeMounts": [{"name": "state"}]}
                    ],
                    "containers": [
                        {"name": "app", "volumeMounts": [{"name": app_volume, **mount}]}
                    ],
                }
            }
        },
    }


VOLUME_PROPERTIES = (
    Property(
        name="pods-with-fsgroup-skip-the-ownership-walk",
        reason=(
            "With fsGroup and no fsGroupChangePolicy, the kubelet walks a volume and resets "
            "group ownership on every file each time the pod mounts it, so a pod on a large "
            "volume such as the shared `media-data` library pays a restart cost that grows with it "
            "(#8220). `OnRootMismatch` skips the walk once the volume root carries the group, "
            "and still chowns a fresh root-owned volume such as navidrome's Longhorn claim. "
            "`pod_shell` emits it beside `fs_group`; a pod that writes its securityContext by "
            "hand sets it there."
        ),
        select=_fs_group_pods,
        offence=_fs_group_walk_offence,
        red=("navidrome", {"fsGroup": 1000}),
        green=("navidrome", {"fsGroup": 1000, "fsGroupChangePolicy": "OnRootMismatch"}),
        more_red=(("navidrome", {"fsGroup": 1000, "fsGroupChangePolicy": "Always"}),),
        must_find=frozenset({"Deployment/maintainerr", "Deployment/navidrome"}),
        allow=MappingProxyType(
            {
                f"Deployment/{name}": (
                    "vendored Flux install (files/gotk-components.yaml); its only volumes are "
                    "emptyDirs, which start empty in every pod, so there is no tree to walk"
                )
                for name in _FLUX_CONTROLLERS
            }
        ),
    ),
    Property(
        name="unbound-run-dir-is-a-seeded-emptydir",
        reason=(
            "pihole's unbound sidecar runs on a read-only root, and unbound calls `fatal_exit` "
            "when it cannot rewrite its RFC 5011 trust anchor in `/var/unbound` after a root-key "
            "probe. So that directory is an emptyDir, and because the emptyDir hides the "
            "image's root hints and anchor, an init container copies the role's copies in. "
            "Without the emptyDir unbound exits after its first validated query; without the "
            "seed it exits at start-up. After a node crash the same pod seeds again, over an "
            "anchor that unbound's uid owns, so a copy without `-f` keeps the pod in init. All "
            "three render green."
        ),
        select=_pihole_instances,
        offence=_unbound_run_dir_offence,
        red=("pihole", _pihole_pod({"persistentVolumeClaim": {"claimName": "x"}}, [])),
        green=("pihole", _pihole_pod({"emptyDir": {}}, [_SEED_MOUNT])),
        more_red=(
            ("pihole", _pihole_pod({"emptyDir": {}}, [])),
            (
                "pihole",
                _pihole_pod({"emptyDir": {}}, [{**_SEED_MOUNT, "readOnly": True}]),
            ),
            ("pihole", _pihole_pod({"emptyDir": {}}, [_SEED_MOUNT], ("cp",))),
        ),
        must_find=PIHOLE_INSTANCES,
    ),
    Property(
        name="slskd-writes-only-its-own-folder-on-the-media-volume",
        reason=(
            "slskd and Soularr handle files from strangers on the Soulseek network. They need "
            "`torrents/slskd` of the shared `media-data` volume, where their downloads land, and "
            "Lidarr does the import. A wider mount lets either one change qBittorrent's downloads, "
            "or the library, which nothing backs up."
        ),
        select=_slskd_deployment,
        offence=_library_write_offence,
        red=("slskd", _slskd_pod()),
        green=("slskd", _slskd_pod(subPath="torrents/slskd")),
        more_red=(
            ("slskd", _slskd_pod(subPath="torrents")),
            ("slskd", _slskd_pod(subPath="media/music")),
        ),
        must_find=frozenset({"slskd"}),
    ),
    Property(
        name="every-app-on-the-media-tree-mounts-one-claim",
        reason=(
            "A download client writes to `torrents/` and a library manager hardlinks into "
            "`media/`. On two volumes the manager copies instead, with no error."
        ),
        select=_media_deployments,
        offence=_other_media_claim_offence,
        red=("sonarr", _media_pod("sonarr-media")),
        green=("sonarr", _media_pod("media-data")),
        must_find=frozenset(
            {
                "jellyfin",
                "lidarr",
                "navidrome",
                "qbittorrent",
                "radarr",
                "slskd",
                "sonarr",
            }
        ),
    ),
    Property(
        name="the-tunnel-sidecar-shares-no-writable-volume",
        reason=(
            "The WireGuard sidecar is root with NET_ADMIN and holds the Mullvad key, and it reads "
            "its configuration and its mod from its volumes at every start. The app beside it "
            "serves strangers, so no other container of the pod may write a volume it mounts."
        ),
        select=_tunnelled_pods,
        offence=_shared_with_sidecar_offence,
        red=("slskd", _tunnelled_pod("state")),
        green=("slskd", _tunnelled_pod("app")),
        more_red=(("slskd", _tunnelled_pod("state", subPath="app")),),
        must_find=frozenset({"qbittorrent", "slskd"}),
    ),
)
