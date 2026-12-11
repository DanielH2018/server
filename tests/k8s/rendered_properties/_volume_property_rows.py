"""Rendered-manifest property rows about a pod's volumes and what they leave writable.

`test_rendered_properties.py` runs these rows beside its own. A row lives here only to keep that
file under the test-module length cap; the rules for what makes a row are in its docstring.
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

# The crowdsec workloads whose container runs the image's entrypoint, by workload name.
CROWDSEC_ENTRYPOINTS = MappingProxyType(
    {"crowdsec": "crowdsec", "crowdsec-node-agent": "crowdsec-agent"}
)
# Adding a path is a tightening; removing one needs evidence from the pod.
CROWDSEC_WRITABLE_PATHS = frozenset({"/etc/crowdsec", "/tmp"})

_EMPTY_DIR = {"emptyDir": {}}


def _crowdsec_entrypoint_workloads(role: str, tpl: str, doc: dict):
    if (
        role == "crowdsec"
        and doc.get("kind") in POD_KINDS
        and doc["metadata"]["name"] in CROWDSEC_ENTRYPOINTS
    ):
        yield doc["metadata"]["name"], doc


def _crowdsec_writable_offence(role: str, doc: dict) -> str | None:
    container = CROWDSEC_ENTRYPOINTS[doc["metadata"]["name"]]
    return unwritable_paths_offence(doc, container, CROWDSEC_WRITABLE_PATHS)


def _crowdsec_workload(name: str, mounts: dict[str, dict]) -> dict:
    """Workload `name` whose read-only entrypoint container mounts each volume at its key."""
    return {
        "metadata": {"name": name},
        "spec": {
            "template": {
                "spec": {
                    "volumes": [
                        {"name": f"v{i}", **source}
                        for i, source in enumerate(mounts.values())
                    ],
                    "containers": [
                        {
                            "name": CROWDSEC_ENTRYPOINTS[name],
                            "securityContext": {"readOnlyRootFilesystem": True},
                            "volumeMounts": [
                                {"name": f"v{i}", "mountPath": path}
                                for i, path in enumerate(mounts)
                            ],
                        }
                    ],
                }
            }
        },
    }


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
        name="crowdsec-entrypoint-write-paths-are-emptydirs",
        reason=(
            "The crowdsec engine and node agent run the image's docker_start.sh on a read-only "
            "root. It rsyncs the staged config into `/etc/crowdsec` and edits it there with "
            "`yq -i`, which writes its temp file to `/tmp` before renaming it over the target, "
            "so every `conf_set` fails without a writable `/tmp`. The LAPI's notification "
            "plugins also open their sockets in `/tmp`. `/var/lib/crowdsec/data` is left out: "
            "the entrypoint exits without a volume there whatever the root, and the LAPI's is "
            "the crowdsec-db claim."
        ),
        select=_crowdsec_entrypoint_workloads,
        offence=_crowdsec_writable_offence,
        red=(
            "crowdsec",
            _crowdsec_workload("crowdsec-node-agent", {"/etc/crowdsec": _EMPTY_DIR}),
        ),
        green=(
            "crowdsec",
            _crowdsec_workload(
                "crowdsec-node-agent",
                {"/etc/crowdsec": _EMPTY_DIR, "/tmp": _EMPTY_DIR},
            ),
        ),
        more_red=(
            (
                "crowdsec",
                _crowdsec_workload(
                    "crowdsec",
                    {
                        "/etc/crowdsec": {"secret": {"secretName": "crowdsec-config"}},
                        "/tmp": _EMPTY_DIR,
                    },
                ),
            ),
        ),
        more_green=(
            (
                "crowdsec",
                _crowdsec_workload(
                    "crowdsec",
                    {
                        "/etc/crowdsec": _EMPTY_DIR,
                        "/var/lib/crowdsec/data": {
                            "persistentVolumeClaim": {"claimName": "crowdsec-db"}
                        },
                        "/tmp": _EMPTY_DIR,
                    },
                ),
            ),
        ),
        must_find=frozenset(CROWDSEC_ENTRYPOINTS),
    ),
)
