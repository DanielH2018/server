"""Rendered-manifest property rows: what a read-only container must find writable.

Each row names the paths one image writes at run time and requires an emptyDir mounted at
each on its read-only container. `test_rendered_properties.py` runs these rows beside its
own; the rules for what makes a row are in its docstring.
"""

from types import MappingProxyType

from _property_table import Property
from _workload_property_rows import POD_KINDS, unwritable_paths_offence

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


# The single-file bundle extracts its native libraries to `/.net`, DOTNET_BUNDLE_EXTRACT_BASE_DIR.
SLSKD_WRITABLE_PATHS = frozenset({"/.net", "/tmp"})


def _slskd_deployment(role: str, tpl: str, doc: dict):
    if role == "slskd" and doc.get("kind") == "Deployment":
        yield doc["metadata"]["name"], doc


def _slskd_writable_offence(role: str, doc: dict) -> str | None:
    return unwritable_paths_offence(doc, "slskd", SLSKD_WRITABLE_PATHS)


# Each n8n Deployment, by name, to its container and the paths it writes.
# Adding a path is a tightening; removing one needs evidence from the pod.
N8N_WRITABLE_PATHS = MappingProxyType(
    {
        "n8n": ("n8n", frozenset({"/home/node", "/tmp"})),
        "n8n-runners": ("n8n-runners", frozenset({"/home/runner", "/tmp"})),
    }
)


def _n8n_deployments(role: str, tpl: str, doc: dict):
    if (
        role == "n8n"
        and doc.get("kind") == "Deployment"
        and doc["metadata"]["name"] in N8N_WRITABLE_PATHS
    ):
        yield doc["metadata"]["name"], doc


def _n8n_writable_offence(role: str, doc: dict) -> str | None:
    container, paths = N8N_WRITABLE_PATHS[doc["metadata"]["name"]]
    return unwritable_paths_offence(doc, container, paths)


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


READ_ONLY_PATH_PROPERTIES = (
    Property(
        name="crowdsec-entrypoint-write-paths-are-emptydirs",
        reason=(
            "The crowdsec engine, the node agent and the agent sidecar in traefik and authelia "
            "run the image's crowdsec_start.sh on a read-only root. It rsyncs the staged config into `/etc/crowdsec` and edits it there with "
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
        name="slskd-read-only-write-paths-are-emptydirs",
        reason=(
            "slskd runs on a read-only root. Its single-file .NET bundle extracts its native "
            "libraries into `/.net`, the image's DOTNET_BUNDLE_EXTRACT_BASE_DIR, so without "
            "an emptyDir there slskd exits at start-up, and the Deployment's Recreate "
            "strategy leaves no old pod serving. `/tmp` is .NET's temp path."
        ),
        select=_slskd_deployment,
        offence=_slskd_writable_offence,
        red=(
            "slskd",
            _read_only_workload(
                "slskd",
                "slskd",
                {"/.net": {"configMap": {"name": "x"}}, "/tmp": _EMPTY_DIR},
            ),
        ),
        green=(
            "slskd",
            _read_only_workload(
                "slskd", "slskd", {"/.net": _EMPTY_DIR, "/tmp": _EMPTY_DIR}
            ),
        ),
        more_red=(
            ("slskd", _read_only_workload("slskd", "slskd", {"/.net": _EMPTY_DIR})),
        ),
        must_find=frozenset({"slskd"}),
    ),
    Property(
        name="n8n-read-only-write-paths-are-emptydirs",
        reason=(
            "n8n and n8n-runners run on a read-only root. n8n npm-installs community nodes "
            "with its cache under `/home/node/.npm`, and SQLite writes the startup VACUUM's "
            "temp copy of the database to `/tmp`. The runners' JavaScript and Python "
            "processes start in their workdir, `/home/runner`, where Code nodes write. A "
            "missing emptyDir fails those writes while the pod still reads Ready."
        ),
        select=_n8n_deployments,
        offence=_n8n_writable_offence,
        red=(
            "n8n",
            _read_only_workload(
                "n8n",
                "n8n",
                {"/home/node/.n8n": {"persistentVolumeClaim": {"claimName": "x"}}},
            ),
        ),
        green=(
            "n8n",
            _read_only_workload(
                "n8n", "n8n", {"/home/node": _EMPTY_DIR, "/tmp": _EMPTY_DIR}
            ),
        ),
        more_red=(
            (
                "n8n",
                _read_only_workload("n8n-runners", "n8n-runners", {"/tmp": _EMPTY_DIR}),
            ),
        ),
        must_find=frozenset({"n8n", "n8n-runners"}),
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
)
