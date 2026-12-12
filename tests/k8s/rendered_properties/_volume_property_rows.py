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

# The workloads whose container runs the crowdsec image's entrypoint, by workload name: the
# engine, the node agent, and the two host pods that carry the agent sidecar.
CROWDSEC_ENTRYPOINTS = MappingProxyType(
    {
        "crowdsec": "crowdsec",
        "crowdsec-node-agent": "crowdsec-agent",
        "traefik": "crowdsec-agent",
        "authelia": "crowdsec-agent",
    }
)
# Adding a path is a tightening; removing one needs evidence from the pod.
CROWDSEC_WRITABLE_PATHS = frozenset({"/etc/crowdsec", "/tmp"})

_EMPTY_DIR = {"emptyDir": {}}


def _crowdsec_entrypoint_workloads(role: str, tpl: str, doc: dict):
    if doc.get("kind") in POD_KINDS and doc["metadata"]["name"] in CROWDSEC_ENTRYPOINTS:
        yield doc["metadata"]["name"], doc


def _crowdsec_writable_offence(role: str, doc: dict) -> str | None:
    container = CROWDSEC_ENTRYPOINTS[doc["metadata"]["name"]]
    return unwritable_paths_offence(doc, container, CROWDSEC_WRITABLE_PATHS)


def _read_only_workload(name: str, container: str, mounts: dict[str, dict]) -> dict:
    """Workload `name` whose read-only `container` mounts each volume at its key."""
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
                            "name": container,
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


# Each read-only karakeep Deployment, by name, to its container and the paths it writes.
# Adding a path is a tightening; removing one needs evidence from the pod.
KARAKEEP_WRITABLE_PATHS = MappingProxyType(
    {
        "karakeep": ("karakeep", frozenset({"/tmp", "/app/apps/web/.next/cache"})),
        "karakeep-meilisearch": ("meilisearch", frozenset({"/tmp"})),
        "karakeep-time-tagger": ("time-tagger", frozenset({"/tmp"})),
    }
)


def _karakeep_read_only_workloads(role: str, tpl: str, doc: dict):
    if (
        role == "karakeep"
        and doc.get("kind") == "Deployment"
        and doc["metadata"]["name"] in KARAKEEP_WRITABLE_PATHS
    ):
        yield doc["metadata"]["name"], doc


def _karakeep_writable_offence(role: str, doc: dict) -> str | None:
    container, paths = KARAKEEP_WRITABLE_PATHS[doc["metadata"]["name"]]
    return unwritable_paths_offence(doc, container, paths)


LIVESYNC_LOCAL_D = frozenset({"/opt/couchdb/etc/local.d"})


def _livesync_deployment(role: str, tpl: str, doc: dict):
    if role == "livesync" and doc.get("kind") == "Deployment":
        yield doc["metadata"]["name"], doc


def _livesync_local_d_offence(role: str, doc: dict) -> str | None:
    return unwritable_paths_offence(doc, "couchdb", LIVESYNC_LOCAL_D)


# Each read-only scrutiny Deployment, by name, to the container that needs a writable /tmp.
SCRUTINY_TMP_CONTAINERS = MappingProxyType(
    {"scrutiny-influxdb": "influxdb", "scrutiny-web": "web"}
)


def _scrutiny_deployments(role: str, tpl: str, doc: dict):
    if (
        role == "scrutiny"
        and doc.get("kind") == "Deployment"
        and doc["metadata"]["name"] in SCRUTINY_TMP_CONTAINERS
    ):
        yield doc["metadata"]["name"], doc


def _scrutiny_tmp_offence(role: str, doc: dict) -> str | None:
    container = SCRUTINY_TMP_CONTAINERS[doc["metadata"]["name"]]
    return unwritable_paths_offence(doc, container, frozenset({"/tmp"}))


# Adding a path is a tightening; removing one needs evidence from the pod.
HOMEPAGE_WRITABLE_PATHS = frozenset({"/app/config", "/tmp"})


def _homepage_deployment(role: str, tpl: str, doc: dict):
    if role == "homepage" and doc.get("kind") == "Deployment":
        yield doc["metadata"]["name"], doc


def _homepage_writable_offence(role: str, doc: dict) -> str | None:
    return unwritable_paths_offence(doc, "homepage", HOMEPAGE_WRITABLE_PATHS)


def _restore_drill_cronjob(role: str, tpl: str, doc: dict):
    if role == "longhorn-restore-drill" and doc.get("kind") == "CronJob":
        yield doc["metadata"]["name"], doc


def _restore_drill_tmp_offence(role: str, doc: dict) -> str | None:
    return unwritable_paths_offence(doc, "longhorn-restore-drill", frozenset({"/tmp"}))


def _restore_drill_cronjob_with(mounts: dict[str, dict]) -> dict:
    job = _read_only_workload(
        "longhorn-restore-drill", "longhorn-restore-drill", mounts
    )
    return {
        "kind": "CronJob",
        "metadata": job["metadata"],
        "spec": {"jobTemplate": {"spec": job["spec"]}},
    }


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
    if not any(
        m["name"] == run_volume and not m.get("readOnly")
        for init in spec.get("initContainers", [])
        for m in init.get("volumeMounts", [])
    ):
        return (
            f"no init container writes {UNBOUND_RUN_DIR}, so unbound starts with no root "
            "hints or trust anchor"
        )
    return None


def _pihole_pod(run_volume: dict, init_mounts: list[dict]) -> dict:
    """A pihole Deployment whose unbound mounts `run_volume` at its run directory."""
    return {
        "metadata": {"name": "pihole"},
        "spec": {
            "template": {
                "spec": {
                    "volumes": [{"name": "unbound-run", **run_volume}],
                    "initContainers": [
                        {"name": "unbound-seed", "volumeMounts": init_mounts}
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
            "The crowdsec engine, the node agent and the agent sidecar in traefik and authelia "
            "run the image's docker_start.sh on a read-only root. It rsyncs the staged config into `/etc/crowdsec` and edits it there with "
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
            _read_only_workload(
                "crowdsec-node-agent", "crowdsec-agent", {"/etc/crowdsec": _EMPTY_DIR}
            ),
        ),
        green=(
            "crowdsec",
            _read_only_workload(
                "crowdsec-node-agent",
                "crowdsec-agent",
                {"/etc/crowdsec": _EMPTY_DIR, "/tmp": _EMPTY_DIR},
            ),
        ),
        more_red=(
            (
                "crowdsec",
                _read_only_workload(
                    "crowdsec",
                    "crowdsec",
                    {
                        "/etc/crowdsec": {"secret": {"secretName": "crowdsec-config"}},
                        "/tmp": _EMPTY_DIR,
                    },
                ),
            ),
        ),
        must_find=frozenset(CROWDSEC_ENTRYPOINTS),
    ),
    Property(
        name="karakeep-read-only-write-paths-are-emptydirs",
        reason=(
            "karakeep, karakeep-meilisearch and karakeep-time-tagger run on a read-only root. The karakeep workers "
            "and the tools they spawn (yt-dlp, monolith, ghostscript, SQLite's temp store) "
            "write to `/tmp`, and Next.js writes its cache under `/app/apps/web/.next/cache`. "
            "Meilisearch spills index builds, the upgrade migration's included, to `/tmp`. "
            "Without the emptyDir each write fails at run time, while the pod still starts "
            "and reads Ready. The time-tagger writes its bookmark cache and its liveness stamp, "
            "`/tmp/healthy`, to `/tmp`; without the emptyDir the probe kills it. "
            "`/run` has its own row, karakeep-run-is-an-emptydir."
        ),
        select=_karakeep_read_only_workloads,
        offence=_karakeep_writable_offence,
        red=(
            "karakeep",
            _read_only_workload(
                "karakeep-meilisearch",
                "meilisearch",
                {"/meili_data": {"persistentVolumeClaim": {"claimName": "x"}}},
            ),
        ),
        green=(
            "karakeep",
            _read_only_workload(
                "karakeep-meilisearch", "meilisearch", {"/tmp": _EMPTY_DIR}
            ),
        ),
        more_red=(
            (
                "karakeep",
                _read_only_workload(
                    "karakeep", "karakeep", {"/app/apps/web/.next/cache": _EMPTY_DIR}
                ),
            ),
        ),
        must_find=frozenset(KARAKEEP_WRITABLE_PATHS),
    ),
    Property(
        name="livesync-couchdb-local-d-is-an-emptydir",
        reason=(
            "livesync's CouchDB runs on a read-only root. Its entrypoint touches and appends "
            "the admin to `local.d/docker.ini` under `set -e`, and CouchDB persists runtime "
            "config changes to the last ini file in that directory. The image's own `local.d` "
            "is on the root, so without the emptyDir the container exits at start-up."
        ),
        select=_livesync_deployment,
        offence=_livesync_local_d_offence,
        red=(
            "livesync",
            _read_only_workload(
                "livesync",
                "couchdb",
                {"/opt/couchdb/data": {"persistentVolumeClaim": {"claimName": "x"}}},
            ),
        ),
        green=(
            "livesync",
            _read_only_workload(
                "livesync", "couchdb", {"/opt/couchdb/etc/local.d": _EMPTY_DIR}
            ),
        ),
        must_find=frozenset({"livesync"}),
    ),
    Property(
        name="scrutiny-tmp-is-an-emptydir",
        reason=(
            "scrutiny's InfluxDB and web containers run on a read-only root. InfluxDB's "
            "entrypoint writes `/tmp/config.json` on first-run setup, when no bolt file exists, "
            "and exits without it. scrutiny-web's SQLite puts its temp files in the first "
            "writable of `/var/tmp`, `/usr/tmp` and `/tmp`, else the read-only working "
            "directory, so a VACUUM or a large sort fails at run time while the pod reads Ready."
        ),
        select=_scrutiny_deployments,
        offence=_scrutiny_tmp_offence,
        red=(
            "scrutiny",
            _read_only_workload(
                "scrutiny-web",
                "web",
                {"/opt/scrutiny/config": {"persistentVolumeClaim": {"claimName": "x"}}},
            ),
        ),
        green=(
            "scrutiny",
            _read_only_workload("scrutiny-influxdb", "influxdb", {"/tmp": _EMPTY_DIR}),
        ),
        must_find=frozenset(SCRUTINY_TMP_CONTAINERS),
    ),
    Property(
        name="homepage-write-paths-are-emptydirs",
        reason=(
            "homepage runs on a read-only root. It copies its config skeleton into "
            "`/app/config` and writes `logs/homepage.log` there, which is also where the "
            "seed-config init container puts the repo's config. `/tmp` is where Node and "
            "any library it loads put a temp file; homepage's own code at v2.10.0 writes "
            "none."
        ),
        select=_homepage_deployment,
        offence=_homepage_writable_offence,
        red=(
            "homepage",
            _read_only_workload("homepage", "homepage", {"/app/config": _EMPTY_DIR}),
        ),
        green=(
            "homepage",
            _read_only_workload(
                "homepage", "homepage", {"/app/config": _EMPTY_DIR, "/tmp": _EMPTY_DIR}
            ),
        ),
        must_find=frozenset({"homepage"}),
    ),
    Property(
        name="restore-drill-tmp-is-an-emptydir",
        reason=(
            "the restore drill's CronJob runs on a read-only root, and its script makes its "
            "manifest with `mktemp /tmp/restore-drill.XXXXXX` and keeps kubectl's cache "
            "under HOME=/tmp. Without the emptyDir the 04:10 UTC run fails at mktemp, "
            "which `land.sh` never exercises."
        ),
        select=_restore_drill_cronjob,
        offence=_restore_drill_tmp_offence,
        red=(
            "longhorn-restore-drill",
            _restore_drill_cronjob_with({"/config": {"configMap": {"name": "x"}}}),
        ),
        green=(
            "longhorn-restore-drill",
            _restore_drill_cronjob_with({"/tmp": _EMPTY_DIR}),
        ),
        must_find=frozenset({"longhorn-restore-drill"}),
    ),
    Property(
        name="unbound-run-dir-is-a-seeded-emptydir",
        reason=(
            "pihole's unbound sidecar runs on a read-only root, and unbound calls `fatal_exit` "
            "when it cannot rewrite its RFC 5011 trust anchor in `/var/unbound` after a root-key "
            "probe. So that directory is an emptyDir, and because the emptyDir hides the "
            "image's root hints and anchor, an init container copies the role's copies in. "
            "Without the emptyDir unbound exits after its first validated query; without the "
            "seed it exits at start-up. Both render green."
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
        ),
        must_find=PIHOLE_INSTANCES,
    ),
)
